"""OBU → IVF 封装。

**为什么需要**：libaom 的 `inspect` 只吃 IVF，裸 OBU 流会报
"Failed to decode frame"（v0.3 research §2 实测）。而我们的
`ElementaryStream` 契约产出裸 OBU（对应 H.26x 的 Annex-B）。

自己写而不调 ffmpeg：IVF 格式极简（32 字节文件头 + 每帧 12 字节头），
且避免「分析工具依赖外部工具产出中间格式」这层绕路 ——
少一个失败点，也少一次进程启动。

格式参考：https://wiki.multimedia.cx/index.php/IVF
"""

from __future__ import annotations

import struct
from pathlib import Path

IVF_SIGNATURE = b"DKIF"
IVF_HEADER_SIZE = 32
IVF_FRAME_HEADER_SIZE = 12
FOURCC_AV1 = b"AV01"


def write_ivf_header(
    out, *, width: int, height: int, frame_rate_num: int = 25,
    frame_rate_den: int = 1, frame_count: int = 0,
) -> None:
    """写 32 字节 IVF 文件头。"""
    out.write(IVF_SIGNATURE)
    out.write(struct.pack("<H", 0))          # version
    out.write(struct.pack("<H", IVF_HEADER_SIZE))
    out.write(FOURCC_AV1)
    out.write(struct.pack("<H", width))
    out.write(struct.pack("<H", height))
    out.write(struct.pack("<I", frame_rate_num))
    out.write(struct.pack("<I", frame_rate_den))
    out.write(struct.pack("<I", frame_count))
    out.write(struct.pack("<I", 0))          # unused


def write_ivf_frame(out, payload: bytes, pts: int) -> None:
    """写一帧：12 字节头（4 字节长度 + 8 字节 PTS）+ 载荷。"""
    out.write(struct.pack("<I", len(payload)))
    out.write(struct.pack("<Q", pts))
    out.write(payload)


def obu_stream_to_ivf(
    obu_data: bytes,
    out_path: Path,
    *,
    width: int,
    height: int,
    frame_rate_num: int = 25,
    frame_rate_den: int = 1,
) -> int:
    """把裸 OBU 流封装为 IVF。返回帧数。

    分帧依据：**temporal delimiter OBU（type 2）标志新时间单元**。
    这是 AV1 规范定义的帧边界（§7.5）。若流中没有 temporal delimiter
    （某些编码器省略），退化为整流一帧 —— 此时 inspect 仍能解码，
    只是 IVF 的帧计数不准（不影响逐块数据）。
    """
    from video_analyzer.syntax.av1.obu_scanner import scan_obus

    obus = scan_obus(obu_data)
    # 按 temporal delimiter 切分时间单元
    units: list[tuple[int, int]] = []
    start = 0
    for obu in obus:
        if obu.obu_type == 2 and obu.offset > start:  # OBU_TEMPORAL_DELIMITER
            units.append((start, obu.offset))
            start = obu.offset
    if start < len(obu_data):
        units.append((start, len(obu_data)))
    if not units:
        units = [(0, len(obu_data))]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as f:
        write_ivf_header(
            f, width=width, height=height,
            frame_rate_num=frame_rate_num, frame_rate_den=frame_rate_den,
            frame_count=len(units),
        )
        for i, (a, b) in enumerate(units):
            write_ivf_frame(f, obu_data[a:b], i)
    return len(units)


def is_ivf(data: bytes) -> bool:
    return data[:4] == IVF_SIGNATURE
