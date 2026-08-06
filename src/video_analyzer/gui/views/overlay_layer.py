"""叠加层渲染（T091、FR-028）。

**整层预渲染为一张 QImage**，而非逐块建 QGraphicsItem ——
UHD 一帧 8160 个宏块，建那么多 item 不可行（plan 风险表）。
着色块用 numpy 直接写像素（最快），线与箭头用 QPainter（数量少）。

多层叠加在同一张 RGBA 图上按 alpha 合成。
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QLineF, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen

from video_analyzer.models.blocks import (
    Arrow,
    BlockOverlay,
    BorderPath,
    ControlPoints,
    FilledPolygon,
    FilledRect,
    LineSegment,
)

ARROW_HEAD_RATIO = 0.3
"""箭头头部占矢量长度的比例（上限由 head_size 限制）。"""


def render_overlays(
    overlays: list[BlockOverlay],
    width: int,
    height: int,
) -> QImage | None:
    """把多个叠加层合成为一张 RGBA 图。

    返回 None 表示没有任何可绘制内容（全部不可用或为空）。
    """
    drawable = [o for o in overlays if o.ok and o.primitives]
    if not drawable or width <= 0 or height <= 0:
        return None

    # RGBA 缓冲，numpy 直接写 —— 着色块占图元的绝大多数
    buf = np.zeros((height, width, 4), dtype=np.uint8)

    vector_layers: list[tuple[BlockOverlay, list]] = []
    for overlay in drawable:
        rects: list[FilledRect] = []
        vectors = []
        for prim in overlay.primitives:
            if isinstance(prim, FilledRect):
                rects.append(prim)
            else:
                vectors.append(prim)
        if rects:
            _blend_rects_vectorized(buf, rects, overlay.opacity)
        if vectors:
            vector_layers.append((overlay, vectors))

    image = QImage(
        np.ascontiguousarray(buf).data, width, height, 4 * width,
        QImage.Format.Format_RGBA8888,
    ).copy()

    # 线与箭头数量少（每宏块最多几个），用 QPainter 画质更好
    if vector_layers:
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for overlay, prims in vector_layers:
            for prim in prims:
                _draw_vector(painter, prim, overlay.opacity)
        painter.end()

    return image


def _blend_rects_vectorized(
    buf: np.ndarray, rects: list[FilledRect], opacity: float
) -> None:
    """一次性混合全部着色块。

    **必须向量化**：UHD 一帧 32400 个宏块，逐块调用 numpy 切片赋值
    实测 300ms，超出 SC-010 的 200ms 预算。
    做法是先在整幅 RGB 图上按矩形范围写颜色（仍是 Python 循环但只做
    切片赋值，无浮点运算），最后一次性做 alpha 合成。
    """
    h, w = buf.shape[:2]

    # 同一叠加层内所有块 alpha 相同（配色表里 alpha 一致），
    # 故可先铺颜色再统一合成。若将来 alpha 不一致，需按 alpha 分组。
    color_map = np.zeros((h, w, 3), dtype=np.uint8)
    alpha_map = np.zeros((h, w), dtype=np.float32)

    for rect in rects:
        x0 = max(0, rect.x)
        y0 = max(0, rect.y)
        x1 = min(w, rect.x + rect.width)
        y1 = min(h, rect.y + rect.height)
        if x1 <= x0 or y1 <= y0:
            continue
        r, g, b, a = rect.rgba
        color_map[y0:y1, x0:x1, 0] = r
        color_map[y0:y1, x0:x1, 1] = g
        color_map[y0:y1, x0:x1, 2] = b
        alpha_map[y0:y1, x0:x1] = (a / 255.0) * opacity

    # 整幅混合，不用布尔掩码 —— 掩码索引在 800 万像素上会产生
    # 大量临时数组，实测比整幅运算更慢（640ms vs 100ms 量级）。
    # alpha=0 处 src*0 + dst*1 == dst，结果与掩码等价。
    #
    # 用整数运算而非 float32：uint16 中间量足够（255*255 < 65536），
    # 且避免 800 万×4 的 float 转换开销。
    a = (alpha_map * 255).astype(np.uint16)[..., None]
    src = color_map.astype(np.uint16)
    dst = buf[..., :3].astype(np.uint16)
    buf[..., :3] = ((src * a + dst * (255 - a)) // 255).astype(np.uint8)
    np.maximum(buf[..., 3], a[..., 0].astype(np.uint8), out=buf[..., 3])


def _qcolor(rgba: tuple[int, int, int, int], opacity: float) -> QColor:
    r, g, b, a = rgba
    return QColor(r, g, b, int(min(255, max(0, a * opacity))))


def _draw_vector(painter: QPainter, prim, opacity: float) -> None:
    if isinstance(prim, Arrow):
        _draw_arrow(painter, prim, opacity)
    elif isinstance(prim, BorderPath):
        _draw_path(painter, prim, opacity)
    elif isinstance(prim, LineSegment):
        pen = QPen(_qcolor(prim.rgba, opacity))
        pen.setWidthF(prim.line_width)
        painter.setPen(pen)
        painter.drawLine(QLineF(prim.x0, prim.y0, prim.x1, prim.y1))
    elif isinstance(prim, FilledPolygon):
        color = _qcolor(prim.rgba, opacity)
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon([QPointF(x, y) for x, y in prim.points])
    elif isinstance(prim, ControlPoints):
        pen = QPen(_qcolor(prim.rgba, opacity))
        pen.setWidthF(1.5)
        painter.setPen(pen)
        for x, y, dx, dy in prim.points:
            painter.drawLine(QLineF(x, y, x + dx, y + dy))
            painter.drawEllipse(QPointF(x, y), 1.5, 1.5)


def _draw_path(painter: QPainter, path: BorderPath, opacity: float) -> None:
    pen = QPen(_qcolor(path.rgba, opacity))
    pen.setWidthF(path.line_width)
    if path.dashed:
        pen.setStyle(Qt.PenStyle.DashLine)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    pts = [QPointF(x, y) for x, y in path.points]
    for i in range(len(pts) - 1):
        painter.drawLine(QLineF(pts[i], pts[i + 1]))


def _draw_arrow(painter: QPainter, arrow: Arrow, opacity: float) -> None:
    """画带箭头的矢量。箭头大小随矢量长度缩放，避免短矢量被箭头淹没。"""
    color = _qcolor(arrow.rgba, opacity)
    pen = QPen(color)
    pen.setWidthF(1.0)
    painter.setPen(pen)

    dx = arrow.x1 - arrow.x0
    dy = arrow.y1 - arrow.y0
    length = (dx * dx + dy * dy) ** 0.5
    painter.drawLine(QLineF(arrow.x0, arrow.y0, arrow.x1, arrow.y1))
    if length < 1.5:
        return

    head = min(arrow.head_size, length * ARROW_HEAD_RATIO)
    ux, uy = dx / length, dy / length
    # 箭头两翼：反方向 ±30°
    for angle in (0.5236, -0.5236):
        cos_a = np.cos(angle)
        sin_a = np.sin(angle)
        bx = -ux * cos_a + uy * sin_a
        by = -uy * cos_a - ux * sin_a
        painter.drawLine(
            QLineF(arrow.x1, arrow.y1, arrow.x1 + bx * head, arrow.y1 + by * head)
        )
