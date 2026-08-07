"""IVF 容器解封装（读方向）。

IVF 是 AV1/VP9 常用的极简容器：32 字节文件头 + 每帧 12 字节头 + 载荷。
SVT-AV1、libaom 的命令行工具默认产出它，libaom 的 `inspect` 也只吃它。

**为什么放在 demux/ 而非 adapters/libaom/**：
按章程 III，容器解封装是 demux 的职责，产出 `ElementaryStream`；
`adapters/libaom/ivf.py` 是**写**方向（OBU → IVF，供 inspect 消费），
属 adapter 的内部实现细节。两者方向相反、职责不同，故分开。

格式参考：https://wiki.multimedia.cx/index.php/IVF
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

IVF_SIGNATURE = b"DKIF"
IVF_HEADER_SIZE = 32
IVF_FRAME_HEADER_SIZE = 12

_FOURCC_CODECS = {
    b"AV01": "av1",
    b"VP90": "vp9",
    b"VP80": "vp8",
}


class IvfError(ValueError):
    """IVF 结构错误。带中文说明（章程 VIII）。"""

    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


@dataclass(frozen=True)
class IvfHeader:
    """IVF 文件头。"""

    codec: str
    """规范编码名（av1 / vp9 / vp8）；未知 fourcc 时为空串。"""
    fourcc: bytes
    width: int
    height: int
    frame_rate_num: int
    frame_rate_den: int
    frame_count: int
    """文件头声明的帧数。**可能与实际帧数不符** —— 边写边封的工具
    常留 0 或写入预估值，故只作参考，不可当权威（章程 I.1）。"""
    header_size: int


def is_ivf(data: bytes) -> bool:
    return data[:4] == IVF_SIGNATURE


def parse_header(data: bytes) -> IvfHeader:
    """解析 32 字节文件头。"""
    if len(data) < IVF_HEADER_SIZE:
        raise IvfError(
            f"IVF 文件头不完整：需 {IVF_HEADER_SIZE} 字节，只有 {len(data)}"
        )
    if not is_ivf(data):
        raise IvfError(f"不是 IVF 文件（签名为 {data[:4]!r}，应为 DKIF）")

    header_size = struct.unpack_from("<H", data, 6)[0]
    fourcc = data[8:12]
    return IvfHeader(
        codec=_FOURCC_CODECS.get(fourcc, ""),
        fourcc=fourcc,
        width=struct.unpack_from("<H", data, 12)[0],
        height=struct.unpack_from("<H", data, 14)[0],
        frame_rate_num=struct.unpack_from("<I", data, 16)[0],
        frame_rate_den=struct.unpack_from("<I", data, 20)[0],
        frame_count=struct.unpack_from("<I", data, 24)[0],
        header_size=header_size or IVF_HEADER_SIZE,
    )


def iter_frames(data: bytes):
    """逐帧产出 ``(pts, payload)``。

    坏流处理：帧头或载荷越界时**停止迭代**而非抛异常 ——
    已完整的帧仍然有效（章程 I.2：坏流不崩溃，尽力而为）。
    调用方若需知道是否截断，用 `extract_obu_stream` 的 issues 返回。
    """
    header = parse_header(data)
    pos = header.header_size

    while pos + IVF_FRAME_HEADER_SIZE <= len(data):
        size = struct.unpack_from("<I", data, pos)[0]
        pts = struct.unpack_from("<Q", data, pos + 4)[0]
        start = pos + IVF_FRAME_HEADER_SIZE
        end = start + size
        if end > len(data):
            return  # 载荷截断，停在此处
        yield pts, data[start:end]
        pos = end


def extract_obu_stream(data: bytes) -> tuple[bytes, list[str]]:
    """IVF → 裸 OBU 流。返回 ``(obu_data, 中文告警列表)``。

    IVF 的每帧载荷本身就是该时间单元的 OBU 序列，故直接拼接即得
    裸 OBU 流 —— 不需要重新插入 temporal delimiter
    （解析器已能按 Frame OBU 划分时间单元）。

    告警而非异常：截断的 IVF 仍能取出前面完整的帧。
    """
    issues: list[str] = []
    header = parse_header(data)

    if header.codec and header.codec != "av1":
        issues.append(
            f"IVF 声明的编码是 {header.codec}（fourcc {header.fourcc!r}），"
            f"本工具的 AV1 路径只处理 AV1"
        )
    elif not header.codec:
        issues.append(f"未知的 IVF fourcc {header.fourcc!r}，按 AV1 尝试解析")

    payloads = [payload for _pts, payload in iter_frames(data)]
    consumed = header.header_size + sum(
        IVF_FRAME_HEADER_SIZE + len(p) for p in payloads
    )
    if consumed < len(data):
        issues.append(
            f"IVF 尾部有 {len(data) - consumed} 字节无法解析（可能截断）"
        )
    if header.frame_count and header.frame_count != len(payloads):
        issues.append(
            f"IVF 文件头声明 {header.frame_count} 帧，实际取出 {len(payloads)} 帧"
        )

    return b"".join(payloads), issues
