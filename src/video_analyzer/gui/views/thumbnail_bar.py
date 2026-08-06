"""缩略图导航条（T077、FR-021）。

按帧类型着色的条带 —— 不做真实缩略图渲染（那需要解码全流，
违反章程 VI.2）。用色块 + 帧号，点击跳转。

这个取舍值得说明：Elecard StreamEye 的缩略图是真实画面，
但那需要预解码全流。v0.1 用色块 + 帧大小柱高表达同样的导航信息，
且索引一完成就可用。真实缩略图留作后续（可按需异步生成）。
"""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QWidget

from video_analyzer.gui.i18n import labels
from video_analyzer.models.frame import FrameIndexEntry

CELL_WIDTH = 14
CELL_HEIGHT = 56
LABEL_HEIGHT = 14


class ThumbnailBar(QWidget):
    """帧类型条带。

    信号 ``frame_selected(decode_order)``。
    """

    frame_selected = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._entries: list[FrameIndexEntry] = []
        self._current = 0
        self._display_order = False
        self.setMinimumHeight(CELL_HEIGHT + LABEL_HEIGHT + 4)
        self.setMouseTracking(True)
        self.setToolTip("点击跳转到该帧")

    # ------------------------------------------------------------ 数据

    def set_entries(self, entries: list[FrameIndexEntry]) -> None:
        self._entries = list(entries)
        self._update_width()
        self.update()

    def set_display_order(self, enabled: bool) -> None:
        """按显示顺序排列（FR-022）。"""
        self._display_order = enabled
        self.update()

    def set_current(self, decode_order: int) -> None:
        self._current = decode_order
        self.update()

    def _ordered(self) -> list[FrameIndexEntry]:
        if self._display_order and all(
            e.display_order is not None for e in self._entries
        ):
            return sorted(self._entries, key=lambda e: e.display_order)
        return self._entries

    def _update_width(self) -> None:
        self.setMinimumWidth(max(1, len(self._entries)) * CELL_WIDTH)

    def sizeHint(self) -> QSize:
        return QSize(
            max(1, len(self._entries)) * CELL_WIDTH, CELL_HEIGHT + LABEL_HEIGHT + 4
        )

    # ------------------------------------------------------------ 绘制

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(40, 40, 44))
        entries = self._ordered()
        if not entries:
            painter.setPen(QColor(150, 150, 150))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "未打开文件"
            )
            return

        max_size = max((e.size_bytes for e in entries), default=1) or 1
        visible = event.rect()

        for i, entry in enumerate(entries):
            x = i * CELL_WIDTH
            if x + CELL_WIDTH < visible.left() or x > visible.right():
                continue  # 视口裁剪 —— 万帧流不能全画

            r, g, b = labels.frame_type_color(entry.frame_type)
            # 柱高按帧大小 —— 一眼看出 I 帧峰值与异常大帧
            ratio = entry.size_bytes / max_size
            bar_h = max(3, int(CELL_HEIGHT * ratio))
            top = CELL_HEIGHT - bar_h + 2

            painter.fillRect(
                QRect(x + 1, top, CELL_WIDTH - 2, bar_h), QColor(r, g, b)
            )
            if entry.is_idr:
                painter.setPen(QColor(255, 255, 255))
                painter.drawRect(QRect(x + 1, 2, CELL_WIDTH - 3, CELL_HEIGHT))

            if entry.decode_order == self._current:
                painter.setPen(QColor(255, 210, 60))
                painter.drawRect(QRect(x, 0, CELL_WIDTH - 1, CELL_HEIGHT + 2))

            # 帧号：太密时只标每 5 帧
            if len(entries) <= 40 or i % 5 == 0:
                painter.setPen(QColor(190, 190, 190))
                num = (
                    entry.display_order
                    if self._display_order and entry.display_order is not None
                    else entry.decode_order
                )
                painter.drawText(
                    QRect(x - 6, CELL_HEIGHT + 2, CELL_WIDTH + 12, LABEL_HEIGHT),
                    Qt.AlignmentFlag.AlignCenter,
                    str(num),
                )

    # ------------------------------------------------------------ 交互

    def _entry_at(self, x: int) -> FrameIndexEntry | None:
        entries = self._ordered()
        idx = x // CELL_WIDTH
        if 0 <= idx < len(entries):
            return entries[idx]
        return None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        entry = self._entry_at(int(event.position().x()))
        if entry is not None:
            self.frame_selected.emit(entry.decode_order)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        entry = self._entry_at(int(event.position().x()))
        if entry is None:
            self.setToolTip("")
            return
        disp = "-" if entry.display_order is None else entry.display_order
        qp = "-" if entry.slice_qp is None else f"{entry.slice_qp:.1f}"
        self.setToolTip(
            f"解码序 {entry.decode_order} / 显示序 {disp}\n"
            f"{labels.FRAME_TYPE_LABELS.get(entry.frame_type, '')}"
            f"{' (IDR)' if entry.is_idr else ''}\n"
            f"大小 {labels.format_bytes(entry.size_bytes)}  QP {qp}"
        )
