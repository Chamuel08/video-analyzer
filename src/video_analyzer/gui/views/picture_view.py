"""解码图视图（T076、FR-018/023/024）。

QGraphicsView 承载：底图 + 叠加层 + 缩放平移。
放大时用最近邻插值 —— 用户要看的是像素本身，不是平滑后的猜测。
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QWheelEvent
from PySide6.QtWidgets import (
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
)

from video_analyzer.models.frame import DecodedFrame

MIN_SCALE = 0.05
MAX_SCALE = 32.0
"""上限 32 倍 —— FR-023 要求至少 8 倍，留足余量看单像素。"""

NEAREST_NEIGHBOUR_THRESHOLD = 1.5
"""超过此缩放倍数切换为最近邻插值（放大看像素），以下用平滑（缩小防锯齿）。"""


def yuv420_to_rgb(frame: DecodedFrame) -> np.ndarray:
    """YUV → RGB（BT.601 有限范围）。

    自己转而不用 ffmpeg 的 rgb 输出：我们需要原始 YUV 平面供
    像素值查询（FR-024），转 RGB 只为显示。
    """
    if not frame.planes:
        return np.zeros((1, 1, 3), dtype=np.uint8)

    shift = 8 if frame.bit_depth <= 8 else frame.bit_depth - 8
    y = frame.planes[0].astype(np.int32)
    if shift > 8:
        y = y >> (shift - 8)
    elif frame.bit_depth > 8:
        y = y >> (frame.bit_depth - 8)

    h, w = y.shape
    if len(frame.planes) < 3:
        gray = np.clip(y, 0, 255).astype(np.uint8)
        return np.dstack([gray, gray, gray])

    def _upsample(plane: np.ndarray) -> np.ndarray:
        p = plane.astype(np.int32)
        if frame.bit_depth > 8:
            p = p >> (frame.bit_depth - 8)
        ph, pw = p.shape
        return np.repeat(np.repeat(p, max(1, h // ph), axis=0), max(1, w // pw), axis=1)[
            :h, :w
        ]

    u = _upsample(frame.planes[1]) - 128
    v = _upsample(frame.planes[2]) - 128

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


def numpy_to_qimage(rgb: np.ndarray) -> QImage:
    """RGB ndarray → QImage。**必须 copy()** —— 否则 numpy 缓冲释放后
    QImage 指向野内存，表现为随机花屏。"""
    h, w, _ = rgb.shape
    contiguous = np.ascontiguousarray(rgb)
    image = QImage(contiguous.data, w, h, 3 * w, QImage.Format.Format_RGB888)
    return image.copy()


class PictureView(QGraphicsView):
    """解码图视图。

    信号：
      * ``pixel_hovered(x, y)`` —— 鼠标所在的图像像素坐标
      * ``block_clicked(x, y)`` —— 点击的图像像素坐标（FR-030 的命中入口）
    """

    pixel_hovered = Signal(int, int)
    block_clicked = Signal(int, int)
    scale_changed = Signal(float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)

        self._base_item = QGraphicsPixmapItem()
        self._scene.addItem(self._base_item)
        self._overlay_item = QGraphicsPixmapItem()
        self._overlay_item.setZValue(10)
        self._scene.addItem(self._overlay_item)

        # 悬停高亮框：始终在最上层，随光标对齐到块网格
        self._hover_box = QGraphicsRectItem()
        pen = QPen(QColor(255, 210, 60), 0)  # 宽度 0 = 缩放无关的 1px
        pen.setCosmetic(True)
        self._hover_box.setPen(pen)
        self._hover_box.setBrush(Qt.BrushStyle.NoBrush)
        self._hover_box.setZValue(20)
        self._hover_box.setVisible(False)
        self._scene.addItem(self._hover_box)

        self._scale = 1.0
        self._frame_size = (0, 0)
        self._block_size = 16

        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setMouseTracking(True)
        self.setBackgroundBrush(Qt.GlobalColor.darkGray)

    # ------------------------------------------------------------ 内容

    def set_frame(self, frame: DecodedFrame) -> None:
        if not frame.ok:
            self.clear()
            return
        rgb = yuv420_to_rgb(frame)
        pixmap = QPixmap.fromImage(numpy_to_qimage(rgb))
        first = self._frame_size != (frame.width, frame.height)
        self._base_item.setPixmap(pixmap)
        self._frame_size = (frame.width, frame.height)
        self._scene.setSceneRect(0, 0, frame.width, frame.height)
        if first:
            self.fit_to_window()

    def set_overlay(self, image: QImage | None) -> None:
        """设置叠加层图像。整层一张 QImage —— UHD 下不能逐块建 item
        （plan 风险表：8160 个 QGraphicsItem/帧不可行）。"""
        if image is None:
            self._overlay_item.setPixmap(QPixmap())
            return
        self._overlay_item.setPixmap(QPixmap.fromImage(image))

    def clear(self) -> None:
        self._base_item.setPixmap(QPixmap())
        self._overlay_item.setPixmap(QPixmap())
        self._hover_box.setVisible(False)
        self._frame_size = (0, 0)

    # ------------------------------------------------------------ 缩放

    @property
    def scale_factor(self) -> float:
        return self._scale

    def set_scale(self, scale: float) -> None:
        scale = max(MIN_SCALE, min(MAX_SCALE, scale))
        self.resetTransform()
        self.scale(scale, scale)
        self._scale = scale
        # 放大看像素用最近邻，缩小防锯齿用平滑（FR-023）
        self.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform,
            scale < NEAREST_NEIGHBOUR_THRESHOLD,
        )
        self.scale_changed.emit(scale)

    def zoom_in(self) -> None:
        self.set_scale(self._scale * 1.25)

    def zoom_out(self) -> None:
        self.set_scale(self._scale / 1.25)

    def zoom_actual(self) -> None:
        self.set_scale(1.0)

    def fit_to_window(self) -> None:
        w, h = self._frame_size
        if not w or not h:
            return
        vp = self.viewport().size()
        scale = min(vp.width() / w, vp.height() / h) * 0.98
        self.set_scale(scale)
        self.centerOn(w / 2, h / 2)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            self.set_scale(self._scale * (1.15 if delta > 0 else 1 / 1.15))
            event.accept()
        else:
            super().wheelEvent(event)

    # ------------------------------------------------------------ 交互

    def _image_pos(self, view_pos) -> tuple[int, int] | None:
        scene_pos: QPointF = self.mapToScene(view_pos)
        x, y = int(scene_pos.x()), int(scene_pos.y())
        w, h = self._frame_size
        if 0 <= x < w and 0 <= y < h:
            return x, y
        return None

    def mouseMoveEvent(self, event) -> None:
        pos = self._image_pos(event.position().toPoint())
        if pos:
            self.pixel_hovered.emit(*pos)
            self._update_hover_box(*pos)
        else:
            self._hover_box.setVisible(False)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_box.setVisible(False)
        super().leaveEvent(event)

    # ------------------------------------------------------ 悬停高亮

    def set_block_size(self, size: int) -> None:
        """设置块网格尺寸。H.264 为 16；后续标准的 CTU/superblock 更大。"""
        self._block_size = max(1, size)

    def _update_hover_box(self, x: int, y: int) -> None:
        """把高亮框对齐到光标所在的块。"""
        size = self._block_size
        bx, by = (x // size) * size, (y // size) * size
        self._hover_box.setRect(bx, by, size, size)
        self._hover_box.setVisible(True)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = self._image_pos(event.position().toPoint())
            if pos:
                self.block_clicked.emit(*pos)
        super().mousePressEvent(event)
