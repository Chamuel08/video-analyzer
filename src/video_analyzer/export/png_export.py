"""当前帧 PNG 导出（T110、FR-039）。

导出解码图 + 叠加层的合成结果。

**不依赖 Qt** —— 用 numpy 合成后经 PNG 编码写出，
这样 CLI（无 GUI 环境）也能导出（章程 V.1）。
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

from video_analyzer.models.blocks import Arrow, BlockOverlay, BorderPath, FilledRect
from video_analyzer.models.frame import DecodedFrame


def frame_to_rgb(frame: DecodedFrame) -> np.ndarray:
    """YUV → RGB（BT.601 有限范围）。

    与 gui/views/picture_view.yuv420_to_rgb 同一算法，
    但不 import Qt —— export 不能依赖 gui（章程 V.1）。
    """
    if not frame.planes:
        return np.zeros((1, 1, 3), dtype=np.uint8)

    y = frame.planes[0].astype(np.int32)
    if frame.bit_depth > 8:
        y = y >> (frame.bit_depth - 8)
    h, w = y.shape

    if len(frame.planes) < 3:
        gray = np.clip(y, 0, 255).astype(np.uint8)
        return np.dstack([gray, gray, gray])

    def _up(plane: np.ndarray) -> np.ndarray:
        p = plane.astype(np.int32)
        if frame.bit_depth > 8:
            p = p >> (frame.bit_depth - 8)
        ph, pw = p.shape
        return np.repeat(
            np.repeat(p, max(1, h // ph), axis=0), max(1, w // pw), axis=1
        )[:h, :w]

    u = _up(frame.planes[1]) - 128
    v = _up(frame.planes[2]) - 128
    c = (y - 16) * 298
    r = (c + 409 * v + 128) >> 8
    g = (c - 100 * u - 208 * v + 128) >> 8
    b = (c + 516 * u + 128) >> 8
    return np.dstack(
        [
            np.clip(r, 0, 255).astype(np.uint8),
            np.clip(g, 0, 255).astype(np.uint8),
            np.clip(b, 0, 255).astype(np.uint8),
        ]
    )


def compose(
    frame: DecodedFrame, overlays: list[BlockOverlay] | None = None
) -> np.ndarray:
    """合成帧与叠加层，返回 RGB 数组。"""
    rgb = frame_to_rgb(frame).copy()
    if not overlays:
        return rgb

    h, w = rgb.shape[:2]
    for overlay in overlays:
        if not overlay.ok:
            continue
        for prim in overlay.primitives:
            if isinstance(prim, FilledRect):
                _blend_rect(rgb, prim, overlay.opacity, w, h)
            elif isinstance(prim, Arrow):
                _draw_line(
                    rgb, prim.x0, prim.y0, prim.x1, prim.y1,
                    prim.rgba, overlay.opacity, w, h,
                )
            elif isinstance(prim, BorderPath):
                pts = prim.points
                for i in range(len(pts) - 1):
                    _draw_line(
                        rgb, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1],
                        prim.rgba, overlay.opacity, w, h,
                    )
    return rgb


def _blend_rect(rgb, rect: FilledRect, opacity: float, w: int, h: int) -> None:
    x0, y0 = max(0, rect.x), max(0, rect.y)
    x1 = min(w, rect.x + rect.width)
    y1 = min(h, rect.y + rect.height)
    if x1 <= x0 or y1 <= y0:
        return
    r, g, b, a = rect.rgba
    alpha = (a / 255.0) * opacity
    if alpha <= 0:
        return
    region = rgb[y0:y1, x0:x1].astype(np.float32)
    src = np.array([r, g, b], dtype=np.float32)
    rgb[y0:y1, x0:x1] = np.clip(
        src * alpha + region * (1 - alpha), 0, 255
    ).astype(np.uint8)


def _draw_line(rgb, x0, y0, x1, y1, rgba, opacity, w, h) -> None:
    """画线（简易 DDA）。CLI 导出用，不追求抗锯齿。"""
    r, g, b, a = rgba
    alpha = (a / 255.0) * opacity
    steps = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
    if steps <= 0:
        return
    xs = np.linspace(x0, x1, steps).astype(np.int32)
    ys = np.linspace(y0, y1, steps).astype(np.int32)
    valid = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
    xs, ys = xs[valid], ys[valid]
    if not len(xs):
        return
    src = np.array([r, g, b], dtype=np.float32)
    old = rgb[ys, xs].astype(np.float32)
    rgb[ys, xs] = np.clip(src * alpha + old * (1 - alpha), 0, 255).astype(np.uint8)


def write_png(rgb: np.ndarray, out_path: Path) -> Path:
    """写 PNG。自己实现编码以避免引入 Pillow 依赖。"""
    h, w = rgb.shape[:2]
    raw = bytearray()
    for y in range(h):
        raw.append(0)  # filter type 0 (None)
        raw.extend(rgb[y].tobytes())

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)  # 8-bit RGB
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + chunk(b"IEND", b"")
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(png)
    return out_path


def export_frame_png(
    frame: DecodedFrame,
    out_path: Path,
    overlays: list[BlockOverlay] | None = None,
) -> Path:
    """导出单帧（含叠加层）为 PNG。"""
    if not frame.ok:
        raise ValueError(f"该帧不可用：{frame.error_zh}")
    return write_png(compose(frame, overlays), out_path)
