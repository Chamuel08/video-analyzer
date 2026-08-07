"""Annex-B NAL 单元扫描与访问单元切分。

只做**结构切分**，不解析语法内容 —— 这使它能在坏流上工作，
也使索引阶段足够快（章程 VI.1：索引只扫边界不解码）。

起始码规则（H.264 附录 B）：NAL 前缀是 ``00 00 01`` 或 ``00 00 00 01``。
载荷内不会出现这两个模式，因为编码器插了 EPB。扫描时**不需要**自己处理
EPB —— 我们找的是起始码，EPB 的作用恰恰是保证载荷里不出现起始码。
EPB 去除发生在下一层（bitreader.extract_rbsp）。

trailing_zero_8bits：NAL 末尾可能跟对齐零字节，须从长度中剔除，
否则 ``length_bytes`` 会把下一个起始码的前导零算进来。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from video_analyzer.models.enums import NalType

# 参数集与 AUD 之类的非 VCL NAL 出现时意味着新 AU 可能开始
VCL_TYPES = frozenset({1, 2, 3, 4, 5, 19, 20, 21})
"""H.264 的 VCL NAL（承载切片数据）类型。"""

AU_DELIMITER_TYPES = frozenset({6, 7, 8, 9, 13, 14, 15})
"""H.264 中这些非 VCL NAL 出现在 VCL 之后时，标志新访问单元开始（§7.4.1.2.3）。"""

# HEVC（§7.4.2.2）：VCL 是 0–31，非 VCL 是 32–63
HEVC_VCL_TYPES = frozenset(range(0, 32))
HEVC_AU_DELIMITER_TYPES = frozenset({32, 33, 34, 35, 39, 40})
"""VPS/SPS/PPS/AUD/前缀SEI/后缀SEI —— 出现在 VCL 之后时标志新 AU。"""

# VVC/H.266（§7.4.2.2）：VCL 是 0–11，非 VCL 是 12–31。
# **与 HEVC 的分界线不同** —— HEVC 在 32 处分界，VVC 在 12 处。
# 硬套 HEVC 的表会把 SPS(15)/PPS(16)/APS(17) 误判为 VCL。
VVC_VCL_TYPES = frozenset(range(0, 12))
VVC_AU_DELIMITER_TYPES = frozenset({12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 23, 24})
"""OPI/DCI/VPS/SPS/PPS/APS(前缀)/APS(后缀)/PH/AUD/EOS/EOB/SEI ——
出现在 VCL 之后时标志新 AU（VVC §7.4.2.4.3）。

注意 VVC 新增了 **PH_NUT(19)**（图像头独立成 NAL），
它是新 AU 的强信号；APS 有前缀(17)与后缀(18)两种。
"""

HEVC_IRAP_TYPES = frozenset(range(16, 24))
"""HEVC 的 IRAP（随机接入点）：BLA/IDR/CRA，对应 H.264 的 IDR。"""

VVC_IRAP_TYPES = frozenset({7, 8, 9})
"""VVC 的 IRAP：IDR_W_RADL(7)、IDR_N_LP(8)、CRA_NUT(9)。

**GDR_NUT(10) 不算 IRAP** —— 渐进解码刷新需要多帧才恢复完整画面，
从它起解会得到不完整图像。跳转入口只认真正可独立解码的点
（章程 I.1：不给用户错误的可跳转承诺）。
"""

_HEADER_BYTES = {"h264": 1, "hevc": 2, "vvc": 2}

_AUD_TYPE = {"h264": 9, "hevc": 35, "vvc": 20}
"""访问单元分隔符的 NAL 类型（各标准取值不同）。"""

_AU_DELIMITERS = {
    "h264": AU_DELIMITER_TYPES,
    "hevc": HEVC_AU_DELIMITER_TYPES,
    "vvc": VVC_AU_DELIMITER_TYPES,
}

MAX_NAL_BYTES = 128 * 1024 * 1024
"""单个 NAL 的长度上限。超过视为码流损坏（边界场景：超大 NAL 保护）。"""


@dataclass(frozen=True)
class RawNal:
    """扫描出的一个 NAL 单元（未解析语法）。"""

    index: int
    """流内序号，从 0 开始。"""

    start_code_offset: int
    """起始码首字节在 ES 中的偏移。"""

    start_code_length: int
    """3 或 4。"""

    payload_offset: int
    """NAL 头首字节（含 forbidden_zero_bit 那个字节）在 ES 中的偏移。"""

    payload_length: int
    """从 payload_offset 起的字节数，已剔除 trailing zeros。"""

    nal_type: int
    nal_ref_idc: int
    """H.264 的 nal_ref_idc。**HEVC 无此字段**，恒为 0 ——
    HEVC 的参考性由 nal_unit_type 本身决定（见 §7.4.2.2）。"""
    forbidden_zero_bit: int
    header_bytes: int = 1
    """NAL 头字节数：H.264 为 1，HEVC 与 VVC 为 2。

    影响 rbsp_body 的起点 —— HEVC/VVC 要跳过两字节才是 RBSP。
    """
    codec: str = "h264"
    """所属标准，决定 NAL 类型表。

    **不能只靠 header_bytes 区分** —— HEVC 与 VVC 都是 2 字节头，
    但类型分界线不同（HEVC 的 VCL 是 0–31，VVC 是 0–11）。
    只看头长度会把 VVC 的 SPS(15)/PPS(16)/APS(17) 误判为 VCL。
    """
    nuh_layer_id: int = 0
    """HEVC 的层标识（多层扩展用）。H.264 恒为 0。"""
    temporal_id: int = 0
    """HEVC 的时域层标识（= temporal_id_plus1 - 1）。H.264 恒为 0。"""
    au_index: int = -1
    """所属访问单元序号；由 assign_access_units 填充。"""

    truncated: bool = False
    """该 NAL 是否因文件截断而不完整。"""

    @property
    def total_length(self) -> int:
        return self.start_code_length + self.payload_length

    @property
    def is_vcl(self) -> bool:
        if self.codec == "vvc":
            return self.nal_type in VVC_VCL_TYPES
        if self.header_bytes == 2:  # HEVC
            return self.nal_type in HEVC_VCL_TYPES
        return self.nal_type in VCL_TYPES

    @property
    def is_irap(self) -> bool:
        """随机接入点：H.264 的 IDR、HEVC 的 BLA/IDR/CRA、VVC 的 IDR/CRA/GDR。"""
        if self.codec == "vvc":
            return self.nal_type in VVC_IRAP_TYPES
        if self.header_bytes == 2:
            return self.nal_type in HEVC_IRAP_TYPES
        return self.nal_type == 5

    @property
    def payload_bit_offset(self) -> int:
        """载荷起始的**绝对比特偏移**（章程 I.3 的定位基准）。"""
        return self.payload_offset * 8

    def payload(self, data: bytes) -> bytes:
        return data[self.payload_offset : self.payload_offset + self.payload_length]

    def rbsp_body(self, data: bytes) -> bytes:
        """跳过 NAL 头后的载荷（待 EPB 去除）。

        头长度按 codec 不同：H.264 一字节，HEVC 两字节。
        """
        start = self.payload_offset + self.header_bytes
        return data[start : self.payload_offset + self.payload_length]

    @property
    def rbsp_bit_base(self) -> int:
        """RBSP 起点的绝对比特偏移 —— 语法解析的 base_bit_offset。"""
        return (self.payload_offset + self.header_bytes) * 8


def _find_start_code(data: bytes, pos: int) -> tuple[int, int] | None:
    """从 pos 起找下一个起始码，返回 (起始码偏移, 起始码长度)。

    用 bytes.find 而非逐字节循环 —— 前者走 C 实现，对 UHD 长流差别显著
    （索引阶段的 I/O 与扫描是 SC-002 的主要成本）。
    """
    n = len(data)
    while pos < n:
        idx = data.find(b"\x00\x00\x01", pos)
        if idx < 0:
            return None
        # 前面再多一个 0 就是 4 字节起始码
        if idx > 0 and data[idx - 1] == 0x00:
            return idx - 1, 4
        return idx, 3
    return None


def _strip_trailing_zeros(data: bytes, start: int, end: int) -> int:
    """剔除 NAL 末尾的对齐零字节，返回有效结束位置。"""
    while end > start and data[end - 1] == 0x00:
        end -= 1
    return end


def scan(data: bytes, *, codec: str = "h264") -> list[RawNal]:
    """扫描全部 NAL 单元。**不抛异常** —— 损坏处标记 truncated 后继续。

    :param codec: "h264"（1 字节 NAL 头）或 "hevc"（2 字节）。
        起始码扫描逻辑二者相同 —— 差异只在头字段的解析。
    """
    header_bytes = _HEADER_BYTES.get(codec, 1)
    nals: list[RawNal] = []
    first = _find_start_code(data, 0)
    if first is None:
        return nals

    sc_offset, sc_len = first
    index = 0
    n = len(data)

    while True:
        payload_offset = sc_offset + sc_len
        nxt = _find_start_code(data, payload_offset)
        raw_end = nxt[0] if nxt else n

        # 剔除尾部对齐零；但若整个 NAL 都是零则保留 1 字节以便报错定位
        payload_end = _strip_trailing_zeros(data, payload_offset, raw_end)
        if payload_end <= payload_offset:
            payload_end = min(payload_offset + 1, n)

        payload_length = payload_end - payload_offset
        truncated = False

        if payload_length <= 0:
            # 起始码在文件末尾，没有载荷
            truncated = True
            payload_length = 0
            header = 0
            header2 = 0
        elif payload_length > MAX_NAL_BYTES:
            truncated = True
            payload_length = MAX_NAL_BYTES
            header = data[payload_offset]
            header2 = data[payload_offset + 1] if payload_length > 1 else 0
        else:
            header = data[payload_offset]
            header2 = (
                data[payload_offset + 1]
                if header_bytes == 2 and payload_length > 1
                else 0
            )
            # 最后一个 NAL 且文件在此结束 —— 无法确认是否完整。
            # 用 raw_end 而非 payload_end：判据是原始末字节是否为 0x00，
            # 而 payload_end 已经把尾部零剔除了。
            if nxt is None:
                truncated = _looks_truncated(data, payload_offset, raw_end)

        nals.append(
            RawNal(
                index=index,
                start_code_offset=sc_offset,
                start_code_length=sc_len,
                payload_offset=payload_offset,
                payload_length=payload_length,
                # 三种头布局各不相同：
                # H.264：forbidden(1) nal_ref_idc(2) nal_unit_type(5)
                # HEVC ：forbidden(1) nal_unit_type(6) nuh_layer_id(6)
                #        temporal_id_plus1(3)  —— 跨两字节
                # VVC  ：forbidden(1) nuh_reserved_zero(1) nuh_layer_id(6)
                #        nal_unit_type(5) temporal_id_plus1(3)
                #
                # **VVC 的 type 在第二字节高 5 位，不在第一字节** ——
                # 硬套 HEVC 的取法会得到完全错误的类型。
                # 依据：trace_headers 显示 nuh_layer_id 在位 2、
                # nal_unit_type 在位 8（见 specs/004 research §2）。
                nal_type=_parse_nal_type(header, header2, codec, header_bytes),
                nal_ref_idc=0 if header_bytes == 2 else (header >> 5) & 0x03,
                forbidden_zero_bit=(header >> 7) & 0x01,
                header_bytes=header_bytes,
                codec=codec,
                nuh_layer_id=_parse_layer_id(header, header2, codec, header_bytes),
                temporal_id=(header2 & 0x07) - 1 if header_bytes == 2 else 0,
                truncated=truncated,
            )
        )
        index += 1

        if nxt is None:
            break
        sc_offset, sc_len = nxt

    return nals


def _parse_nal_type(header: int, header2: int, codec: str, header_bytes: int) -> int:
    """按标准取 nal_unit_type。见 scan() 内的头布局注释。"""
    if codec == "vvc":
        return (header2 >> 3) & 0x1F
    if header_bytes == 2:  # HEVC
        return (header >> 1) & 0x3F
    return header & 0x1F


def _parse_layer_id(header: int, header2: int, codec: str, header_bytes: int) -> int:
    """按标准取 nuh_layer_id。"""
    if codec == "vvc":
        return header & 0x3F
    if header_bytes == 2:  # HEVC
        return ((header & 0x01) << 5) | (header2 >> 3)
    return 0


def _looks_truncated(data: bytes, start: int, end: int) -> bool:
    """末尾 NAL 是否疑似截断。

    判据：合法 NAL 的 RBSP 尾部必有 rbsp_stop_one_bit，
    故最后一个字节不可能是 0x00。这是启发式判断，会漏报但不误报。
    """
    if end - start < 2:
        return True
    return data[end - 1] == 0x00


def assign_access_units(
    nals: list[RawNal],
    first_mb_zero: dict[int, bool],
    *,
    codec: str = "h264",
) -> list[RawNal]:
    """切分访问单元，返回填好 au_index 的新列表。

    AU 边界判定（H.264 §7.4.1.2.4 的简化）：
    * VCL NAL 且 ``first_mb_in_slice == 0`` → 新图像的第一个切片
    * AUD(9) 出现 → 新 AU
    * 参数集/SEI 出现在 VCL 之后 → 新 AU 的前导

    :param first_mb_zero: NAL index → 该 VCL NAL 的 first_mb_in_slice 是否为 0。
        由上层解析 slice header 后提供；缺失的条目按 True 处理
        （即每个 VCL NAL 各自成帧）——保守但不会把两帧合并。
    """
    result: list[RawNal] = []
    au = -1
    seen_vcl = False
    # 前导 NAL（AUD/参数集/SEI）已为下一个 AU 开好号时置位，
    # 使紧随的首个 VCL 归入该 AU 而非再开一个 —— 这是 AUD 与参数集
    # 出现在帧首时最常见的排布。
    au_opened_by_prefix = False

    for nal in nals:
        starts_new = False
        if nal.is_vcl:
            if first_mb_zero.get(nal.index, True) and not au_opened_by_prefix:
                starts_new = True
        elif nal.nal_type == _AUD_TYPE.get(codec, 9):
            starts_new = not au_opened_by_prefix or seen_vcl
        elif nal.nal_type in _AU_DELIMITERS.get(codec, AU_DELIMITER_TYPES) and seen_vcl:
            starts_new = True

        if starts_new or au < 0:
            au += 1
            seen_vcl = False
            au_opened_by_prefix = not nal.is_vcl

        if nal.is_vcl:
            seen_vcl = True
            au_opened_by_prefix = False

        result.append(_with_au(nal, au))

    return result


def _with_au(nal: RawNal, au_index: int) -> RawNal:
    return RawNal(
        index=nal.index,
        start_code_offset=nal.start_code_offset,
        start_code_length=nal.start_code_length,
        payload_offset=nal.payload_offset,
        payload_length=nal.payload_length,
        nal_type=nal.nal_type,
        nal_ref_idc=nal.nal_ref_idc,
        forbidden_zero_bit=nal.forbidden_zero_bit,
        au_index=au_index,
        truncated=nal.truncated,
    )


def summarize(nals: list[RawNal], *, codec: str = "h264") -> dict[str, int]:
    """按类型统计，供 ``va probe`` 与诊断使用。"""
    counts: dict[str, int] = {}
    for nal in nals:
        key = NalType.from_value(nal.nal_type).name.lower()
        counts[key] = counts.get(key, 0) + 1
    return counts
