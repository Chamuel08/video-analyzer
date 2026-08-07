"""OBU 扫描（AV1 §5.3）。

**与 `nal_scanner` 并列而非替换** —— AV1 的码流单元结构与 H.26x
根本不同：

| | H.26x NAL | AV1 OBU |
|---|---|---|
| 边界 | 起始码 `00 00 01` | 显式 size 字段（LEB128） |
| 长度 | 靠扫下一个起始码 | 头里就有 |
| 防冲突 | EPB（emulation prevention） | 不需要 |

故 OBU 不需要「扫起始码」也不需要「去 EPB」——
`bitreader.extract_rbsp` 对 AV1 不适用（v0.3 的架构影响点之一）。

`RawObu` 与 `RawNal` 满足相似的鸭子接口（index/offset/rbsp_body/
rbsp_bit_base），使上层能以统一方式处理，但**不强行共用一个类** ——
硬套会让两边都别扭（见 spec 里 `NalUnit` 是否泛化的讨论）。
"""

from __future__ import annotations

from dataclasses import dataclass

# obu_type（AV1 §6.2.2）
OBU_SEQUENCE_HEADER = 1
OBU_TEMPORAL_DELIMITER = 2
OBU_FRAME_HEADER = 3
OBU_TILE_GROUP = 4
OBU_METADATA = 5
OBU_FRAME = 6
OBU_REDUNDANT_FRAME_HEADER = 7
OBU_TILE_LIST = 8
OBU_PADDING = 15

OBU_TYPE_NAMES_ZH: dict[int, str] = {
    0: "保留",
    1: "序列头 (Sequence Header)",
    2: "时间分隔符 (Temporal Delimiter)",
    3: "帧头 (Frame Header)",
    4: "分块组 (Tile Group)",
    5: "元数据 (Metadata)",
    6: "帧 (Frame)",
    7: "冗余帧头 (Redundant Frame Header)",
    8: "分块列表 (Tile List)",
    15: "填充 (Padding)",
}

FRAME_CARRYING_TYPES = frozenset(
    {OBU_FRAME_HEADER, OBU_FRAME, OBU_REDUNDANT_FRAME_HEADER}
)
"""承载帧头信息的 OBU 类型。"""

MAX_OBU_BYTES = 128 * 1024 * 1024
MAX_LEB128_BYTES = 8
"""LEB128 上限（AV1 §4.10.5 规定最多 8 字节）。"""


def obu_type_label_zh(obu_type: int) -> str:
    if obu_type in OBU_TYPE_NAMES_ZH:
        return OBU_TYPE_NAMES_ZH[obu_type]
    return f"保留 ({obu_type})"


@dataclass(frozen=True)
class RawObu:
    """扫描出的一个 OBU（未解析载荷）。"""

    index: int
    offset: int
    """OBU 头首字节在流中的偏移。"""

    header_size: int
    """OBU 头字节数（1 或 2，含扩展）+ size 字段的 LEB128 长度。"""

    payload_offset: int
    """载荷起始偏移（跳过头与 size 字段）。"""

    payload_size: int
    obu_type: int
    has_extension: bool
    has_size_field: bool
    temporal_id: int = 0
    spatial_id: int = 0
    au_index: int = -1
    """所属时间单元序号；由 parser._assign_obu_au 填充。"""
    truncated: bool = False

    @property
    def total_size(self) -> int:
        return self.header_size + self.payload_size

    @property
    def end_offset(self) -> int:
        return self.payload_offset + self.payload_size

    @property
    def is_frame_related(self) -> bool:
        return self.obu_type in FRAME_CARRYING_TYPES

    @property
    def label_zh(self) -> str:
        return obu_type_label_zh(self.obu_type)

    def payload(self, data: bytes) -> bytes:
        return data[self.payload_offset : self.payload_offset + self.payload_size]

    # ------------------ 与 RawNal 对齐的鸭子接口（便于上层统一处理）

    @property
    def start_code_offset(self) -> int:
        """OBU 无起始码；返回 OBU 头偏移以对齐 RawNal 的语义。"""
        return self.offset

    @property
    def total_length(self) -> int:
        return self.total_size

    @property
    def is_vcl(self) -> bool:
        """载荷含编码数据的 OBU（对应 H.26x 的 VCL NAL）。"""
        return self.obu_type in (OBU_FRAME, OBU_TILE_GROUP)

    @property
    def is_irap(self) -> bool:
        """AV1 的随机接入点由 frame_type 决定，OBU 层判不出 —— 恒 False。

        真正的判定在 frame header 解析后（frame_type == KEY_FRAME）。
        这里如实返回 False 而非猜（章程 I.1）。
        """
        return False

    def rbsp_body(self, data: bytes) -> bytes:
        """OBU 载荷。**无需去 EPB** —— AV1 用显式 size 而非起始码，
        不存在 emulation prevention。"""
        return self.payload(data)

    @property
    def rbsp_bit_base(self) -> int:
        return self.payload_offset * 8


def read_leb128(data: bytes, pos: int) -> tuple[int, int]:
    """读 LEB128 变长整数（AV1 §4.10.5）。

    :return: (值, 消费的字节数)
    :raises ValueError: 超过 8 字节上限或数据不足
    """
    value = 0
    for i in range(MAX_LEB128_BYTES):
        if pos + i >= len(data):
            raise ValueError(f"LEB128 数据不足（偏移 {pos}）")
        byte = data[pos + i]
        value |= (byte & 0x7F) << (i * 7)
        if not (byte & 0x80):
            return value, i + 1
    raise ValueError(f"LEB128 超过 {MAX_LEB128_BYTES} 字节上限（偏移 {pos}）")


def scan_obus(data: bytes) -> list[RawObu]:
    """扫描全部 OBU。**不抛异常** —— 损坏处标记 truncated 后停止。

    与 nal_scanner 的关键差异：靠 size 字段前进而非搜起始码，
    故一处损坏会导致后续全部无法定位（不像 NAL 能重新同步到起始码）。
    这是 AV1 的结构特性，不是实现缺陷。
    """
    obus: list[RawObu] = []
    pos = 0
    index = 0
    n = len(data)

    while pos < n:
        if pos + 1 > n:
            break
        header = data[pos]
        # obu_forbidden_bit(1) type(4) extension_flag(1) has_size_field(1) reserved(1)
        obu_type = (header >> 3) & 0x0F
        has_extension = bool((header >> 2) & 0x01)
        has_size = bool((header >> 1) & 0x01)

        cursor = pos + 1
        temporal_id = spatial_id = 0
        if has_extension:
            if cursor >= n:
                obus.append(_truncated_obu(index, pos, obu_type, has_extension, has_size))
                break
            ext = data[cursor]
            temporal_id = (ext >> 5) & 0x07
            spatial_id = (ext >> 3) & 0x03
            cursor += 1

        if has_size:
            try:
                payload_size, leb_len = read_leb128(data, cursor)
            except ValueError:
                obus.append(_truncated_obu(index, pos, obu_type, has_extension, has_size))
                break
            cursor += leb_len
        else:
            # 无 size 字段：载荷延伸到流尾（AV1 §5.3.1 允许，但少见）
            payload_size = n - cursor

        if payload_size > MAX_OBU_BYTES or cursor + payload_size > n:
            payload_size = max(0, n - cursor)
            obus.append(
                RawObu(
                    index=index, offset=pos, header_size=cursor - pos,
                    payload_offset=cursor, payload_size=payload_size,
                    obu_type=obu_type, has_extension=has_extension,
                    has_size_field=has_size, temporal_id=temporal_id,
                    spatial_id=spatial_id, truncated=True,
                )
            )
            break

        obus.append(
            RawObu(
                index=index, offset=pos, header_size=cursor - pos,
                payload_offset=cursor, payload_size=payload_size,
                obu_type=obu_type, has_extension=has_extension,
                has_size_field=has_size, temporal_id=temporal_id,
                spatial_id=spatial_id,
            )
        )
        pos = cursor + payload_size
        index += 1

    return obus


def _truncated_obu(index, offset, obu_type, has_ext, has_size) -> RawObu:
    return RawObu(
        index=index, offset=offset, header_size=1,
        payload_offset=offset + 1, payload_size=0,
        obu_type=obu_type, has_extension=has_ext,
        has_size_field=has_size, truncated=True,
    )


def summarize(obus: list[RawObu]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for obu in obus:
        key = obu_type_label_zh(obu.obu_type)
        counts[key] = counts.get(key, 0) + 1
    return counts
