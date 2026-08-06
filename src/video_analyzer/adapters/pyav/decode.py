"""像素解码（PyAV 实现）。

替代 ``ffmpeg -vf select -f rawvideo`` 子进程。

与子进程实现的关键差异：PyAV 是**顺序解码**，没有 `-vf select` 那样的
帧筛选。故按 GOP 粒度批量解码时，需先 seek 到关键帧再顺序解到目标 ——
这与 frame_locator 的策略天然吻合（章程 VI.2）。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from video_analyzer.models.enums import AvailabilityState, SourceKind
from video_analyzer.models.frame import DecodedFrame

_SUPPORTED_FORMATS = {
    "yuv420p": 3,
    "yuv422p": 3,
    "yuv444p": 3,
    "gray": 1,
    "yuv420p10le": 3,
    "yuv422p10le": 3,
}


def supported_pixel_formats() -> frozenset[str]:
    return frozenset(_SUPPORTED_FORMATS)


def _planes_from_frame(frame, pix_fmt: str) -> tuple[np.ndarray, ...]:
    """从 PyAV VideoFrame 取各平面。

    ``to_ndarray`` 对 planar YUV 返回竖直堆叠的单数组，需按平面几何切开。
    直接读 frame.planes 更可靠 —— 但要处理 line stride 对齐。
    """
    arrays = []
    depth = 2 if pix_fmt.endswith(("10le", "12le", "16le")) else 1
    dtype = np.uint16 if depth == 2 else np.uint8

    for i, plane in enumerate(frame.planes):
        buf = np.frombuffer(bytes(plane), dtype=np.uint8)
        h = plane.height
        stride = plane.line_size
        # 去掉行尾填充（stride 可能大于实际宽度）
        rows = buf[: h * stride].reshape(h, stride)
        width_bytes = plane.width * depth
        trimmed = rows[:, :width_bytes]
        if depth == 2:
            arrays.append(
                np.ascontiguousarray(trimmed).view(dtype).reshape(h, plane.width)
            )
        else:
            arrays.append(np.ascontiguousarray(trimmed))
    return tuple(arrays)


def decode_range(
    es_path: Path,
    *,
    start_frame: int,
    count: int,
    width: int,
    height: int,
    pix_fmt: str = "yuv420p",
    cancel=None,
) -> list[DecodedFrame]:
    """解码从 start_frame 起的 count 帧（解码顺序）。

    失败时返回带 error 的 DecodedFrame 而非抛异常（FR-025、章程 II.2）。
    """
    if pix_fmt not in _SUPPORTED_FORMATS:
        return [
            DecodedFrame.failed(
                start_frame + i,
                f"暂不支持的像素格式：{pix_fmt}",
                state=AvailabilityState.UNAVAILABLE_UNSUPPORTED,
            )
            for i in range(count)
        ]

    try:
        import av
    except ImportError as exc:  # pragma: no cover
        return [
            DecodedFrame.failed(
                start_frame + i,
                f"PyAV 不可用：{exc}",
                state=AvailabilityState.UNAVAILABLE_TOOL_MISSING,
            )
            for i in range(count)
        ]

    try:
        container = av.open(str(es_path))
    except Exception as exc:  # noqa: BLE001
        return [
            DecodedFrame.failed(start_frame + i, f"无法打开 ES：{exc}")
            for i in range(count)
        ]

    frames: list[DecodedFrame] = []
    try:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"  # 多线程解码，提升长流吞吐
        end = start_frame + count

        for i, frame in enumerate(container.decode(stream)):
            if cancel is not None and i % 32 == 0:
                cancel.raise_if_cancelled()
            if i < start_frame:
                continue
            if i >= end:
                break
            frames.append(
                _to_decoded(frame, i, width, height, pix_fmt)
            )
    except Exception as exc:  # noqa: BLE001
        from video_analyzer.adapters.ffmpeg.runner import Cancelled

        if isinstance(exc, Cancelled):
            raise
        # 已解出的帧保留，其余标错误 —— 部分成功优于全盘失败（章程 II.2）
        while len(frames) < count:
            frames.append(
                DecodedFrame.failed(
                    start_frame + len(frames), f"解码失败：{exc}"
                )
            )
    finally:
        container.close()

    # 流尾不足 count 帧 —— 补足为「输出不完整」而非静默少给
    while len(frames) < count:
        frames.append(
            DecodedFrame.failed(
                start_frame + len(frames),
                "解码输出不完整（可能是流尾或损坏帧）",
            )
        )
    return frames


def _to_decoded(
    frame, decode_order: int, width: int, height: int, pix_fmt: str
) -> DecodedFrame:
    """VideoFrame → DecodedFrame。"""
    # 若解码出的格式与预期不同（如 SPS 声明 4:2:0 但实际 4:2:2），
    # 按实际格式记录 —— 不谎报（章程 I）
    actual_fmt = frame.format.name
    if actual_fmt not in _SUPPORTED_FORMATS:
        try:
            frame = frame.reformat(format=pix_fmt)
            actual_fmt = pix_fmt
        except Exception:  # noqa: BLE001
            return DecodedFrame.failed(
                decode_order,
                f"无法转换像素格式 {actual_fmt} → {pix_fmt}",
                state=AvailabilityState.UNAVAILABLE_UNSUPPORTED,
            )

    planes = _planes_from_frame(frame, actual_fmt)
    depth = 10 if actual_fmt.endswith("10le") else 8
    return DecodedFrame(
        decode_order=decode_order,
        availability=AvailabilityState.AVAILABLE,
        width=frame.width or width,
        height=frame.height or height,
        bit_depth=depth,
        pixel_format=actual_fmt,
        planes=planes,
        source=SourceKind.FFMPEG_DECODE,
    )
