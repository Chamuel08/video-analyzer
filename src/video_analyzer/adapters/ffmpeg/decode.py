"""像素解码（T063、FR-018/019/025）。

按 **GOP 粒度批量解码**而非单帧 —— 进程启动开销约 30–50ms，
逐帧调用会让顺序浏览卡顿（plan 风险表）。

解码失败时返回 ``DecodedFrame.failed(...)`` 而非抛异常：
「这一帧解不出来」是正常状态，语法层功能不受影响（章程 II.2）。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from video_analyzer.adapters.ffmpeg.runner import (
    CancelToken,
    ExternalToolError,
    run,
)
from video_analyzer.models.enums import AvailabilityState, SourceKind
from video_analyzer.models.frame import DecodedFrame

# 输出格式固定为 rawvideo，按需转成 yuv420p/yuv422p 等
_PIX_FMT_PLANES = {
    "yuv420p": ((1, 1), (2, 2), (2, 2)),
    "yuv422p": ((1, 1), (2, 1), (2, 1)),
    "yuv444p": ((1, 1), (1, 1), (1, 1)),
    "gray": ((1, 1),),
    "yuv420p10le": ((1, 1), (2, 2), (2, 2)),
    "yuv422p10le": ((1, 1), (2, 1), (2, 1)),
}
"""像素格式 → 各平面的 (水平, 垂直) 下采样因子。"""


def plane_shapes(
    pix_fmt: str, width: int, height: int
) -> list[tuple[int, int]] | None:
    factors = _PIX_FMT_PLANES.get(pix_fmt)
    if factors is None:
        return None
    return [
        ((height + fy - 1) // fy, (width + fx - 1) // fx) for fx, fy in factors
    ]


def _bytes_per_sample(pix_fmt: str) -> int:
    return 2 if pix_fmt.endswith(("10le", "12le", "16le")) else 1


def decode_range(
    es_path: Path,
    *,
    start_frame: int,
    count: int,
    width: int,
    height: int,
    pix_fmt: str = "yuv420p",
    cancel: CancelToken | None = None,
) -> list[DecodedFrame]:
    """解码从 start_frame 起的 count 帧（解码顺序）。

    用 ``-vf select`` 按解码序号筛帧而非 ``-ss`` 时间定位 ——
    裸流没有时间戳，且我们要的是精确的解码序号（FR-019）。
    """
    shapes = plane_shapes(pix_fmt, width, height)
    if shapes is None:
        return [
            DecodedFrame.failed(
                start_frame + i,
                f"暂不支持的像素格式：{pix_fmt}",
                state=AvailabilityState.UNAVAILABLE_UNSUPPORTED,
            )
            for i in range(count)
        ]

    bps = _bytes_per_sample(pix_fmt)
    frame_bytes = sum(h * w for h, w in shapes) * bps
    end_frame = start_frame + count

    argv = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(es_path),
        "-vf",
        f"select='between(n\\,{start_frame}\\,{end_frame - 1})'",
        "-vsync",
        "0",
        "-pix_fmt",
        pix_fmt,
        "-f",
        "rawvideo",
        "-",
    ]

    try:
        raw = _run_binary(argv, cancel=cancel)
    except ExternalToolError as exc:
        return [
            DecodedFrame.failed(start_frame + i, f"解码失败：{exc.message_zh}")
            for i in range(count)
        ]

    frames: list[DecodedFrame] = []
    for i in range(count):
        chunk = raw[i * frame_bytes : (i + 1) * frame_bytes]
        if len(chunk) < frame_bytes:
            frames.append(
                DecodedFrame.failed(
                    start_frame + i,
                    "解码输出不完整（可能是流尾或损坏帧）",
                )
            )
            continue
        frames.append(
            _frame_from_bytes(
                chunk,
                decode_order=start_frame + i,
                shapes=shapes,
                width=width,
                height=height,
                pix_fmt=pix_fmt,
                bps=bps,
            )
        )
    return frames


def _frame_from_bytes(
    chunk: bytes,
    *,
    decode_order: int,
    shapes: list[tuple[int, int]],
    width: int,
    height: int,
    pix_fmt: str,
    bps: int,
) -> DecodedFrame:
    dtype = np.uint16 if bps == 2 else np.uint8
    planes = []
    offset = 0
    for h, w in shapes:
        size = h * w * bps
        arr = np.frombuffer(chunk[offset : offset + size], dtype=dtype).reshape(h, w)
        planes.append(arr)
        offset += size
    return DecodedFrame(
        decode_order=decode_order,
        availability=AvailabilityState.AVAILABLE,
        width=width,
        height=height,
        bit_depth=10 if bps == 2 else 8,
        pixel_format=pix_fmt,
        planes=tuple(planes),
        source=SourceKind.FFMPEG_DECODE,
    )


def _run_binary(argv: list[str], *, cancel: CancelToken | None) -> bytes:
    """跑 ffmpeg 并取二进制 stdout。

    runner.run 处理的是文本输出，这里需要 bytes，故单独实现 ——
    但仍在 adapters/ 内，不违反章程 IV.1。
    """
    try:
        proc = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
    except OSError as exc:
        raise ExternalToolError(f"无法启动 {argv[0]}：{exc}", argv=argv) from exc

    if cancel is None:
        out, err = proc.communicate(timeout=300)
    else:
        out_chunks: list[bytes] = []
        while True:
            try:
                out, err = proc.communicate(timeout=0.1)
                out_chunks.append(out)
                break
            except subprocess.TimeoutExpired:
                if cancel.cancelled:
                    proc.kill()
                    proc.communicate()
                    from video_analyzer.adapters.ffmpeg.runner import Cancelled

                    raise Cancelled() from None
        out = b"".join(out_chunks)

    if proc.returncode != 0:
        raise ExternalToolError(
            f"{argv[0]} 解码失败",
            argv=argv,
            returncode=proc.returncode,
            stderr=err.decode("utf8", "replace") if err else "",
        )
    return out
