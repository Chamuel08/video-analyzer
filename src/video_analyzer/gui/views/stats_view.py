"""统计视图（T101–T105、FR-032–036）。

帧大小柱状图 + QP 曲线 + GOP 摘要。点击柱/点跳转到该帧（FR-035）。

万帧流的处理：pyqtgraph 自带视口裁剪与降采样，但柱状图的 BarGraphItem
在万级数据上仍慢，故超过阈值改用 PlotCurveItem 的填充曲线
（视觉上等价，绘制快一个量级）。**导出数据始终完整**（FR-036）。
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from video_analyzer.models import palette
from video_analyzer.models.enums import FrameType
from video_analyzer.models.frame import FrameIndexEntry
from video_analyzer.models.stats import StreamStatistics

BAR_MODE_MAX_FRAMES = 2000
"""超过此帧数改用填充曲线绘制（柱状图在万级数据上过慢）。"""

pg.setConfigOptions(antialias=False, background=(40, 40, 44), foreground=(200, 200, 200))


class StatsView(QWidget):
    """统计面板。信号 ``frame_selected(decode_order)``（FR-035）。"""

    frame_selected = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._entries: list[FrameIndexEntry] = []

        self.summary = QLabel("")
        self.summary.setWordWrap(True)

        self.size_plot = pg.PlotWidget(title="帧大小（字节）")
        self.size_plot.setLabel("bottom", "帧号（解码序）")
        self.size_plot.showGrid(x=False, y=True, alpha=0.25)

        self.qp_plot = pg.PlotWidget(title="平均 QP")
        self.qp_plot.setLabel("bottom", "帧号（解码序）")
        self.qp_plot.showGrid(x=False, y=True, alpha=0.25)
        self.qp_plot.setYRange(0, 51)
        # 两图横轴联动 —— 缩放一个另一个跟随（FR-036）
        self.qp_plot.setXLink(self.size_plot)

        for plot in (self.size_plot, self.qp_plot):
            plot.scene().sigMouseClicked.connect(self._on_click)

        self._marker_size = pg.InfiniteLine(angle=90, pen=pg.mkPen((255, 210, 60), width=1))
        self._marker_qp = pg.InfiniteLine(angle=90, pen=pg.mkPen((255, 210, 60), width=1))
        self.size_plot.addItem(self._marker_size)
        self.qp_plot.addItem(self._marker_qp)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.summary)
        layout.addWidget(self.size_plot, 3)
        layout.addWidget(self.qp_plot, 2)

    # ------------------------------------------------------------ 数据

    def set_data(
        self, entries: list[FrameIndexEntry], stats: StreamStatistics
    ) -> None:
        self._entries = list(entries)
        self.size_plot.clear()
        self.qp_plot.clear()
        self.size_plot.addItem(self._marker_size)
        self.qp_plot.addItem(self._marker_qp)

        if not entries:
            self.summary.setText("未打开文件")
            return

        self._plot_sizes(entries)
        self._plot_qp(entries)
        self.summary.setText(_summary_text(stats))

    def _plot_sizes(self, entries: list[FrameIndexEntry]) -> None:
        x = np.arange(len(entries))
        y = np.array([e.size_bytes for e in entries], dtype=np.int64)

        if len(entries) <= BAR_MODE_MAX_FRAMES:
            # 按帧类型分组画柱 —— 一眼看出 I 帧峰值
            for ft in (FrameType.I, FrameType.P, FrameType.B, FrameType.SI,
                       FrameType.SP, FrameType.UNKNOWN):
                idx = [i for i, e in enumerate(entries) if e.frame_type is ft]
                if not idx:
                    continue
                r, g, b = palette.frame_type_color(ft)
                self.size_plot.addItem(
                    pg.BarGraphItem(
                        x=np.array(idx), height=y[idx], width=0.85,
                        brush=pg.mkBrush(r, g, b), pen=None,
                    )
                )
        else:
            # 万帧流：填充曲线 + I 帧标记（柱状图太慢）
            self.size_plot.plot(
                x, y, pen=pg.mkPen((110, 160, 210), width=1),
                fillLevel=0, brush=(110, 160, 210, 90),
            )
            idr = [i for i, e in enumerate(entries) if e.is_idr]
            if idr:
                r, g, b = palette.frame_type_color(FrameType.I)
                self.size_plot.plot(
                    np.array(idr), y[idr], pen=None, symbol="t",
                    symbolSize=6, symbolBrush=(r, g, b), symbolPen=None,
                )

    def _plot_qp(self, entries: list[FrameIndexEntry]) -> None:
        pairs = [
            (i, e.slice_qp) for i, e in enumerate(entries) if e.slice_qp is not None
        ]
        if not pairs:
            # QP 全不可得（轻量索引）—— 显式说明而非画空图（章程 I.1）
            text = pg.TextItem("QP 不可用（轻量索引模式）", color=(200, 170, 90))
            self.qp_plot.addItem(text)
            text.setPos(0, 25)
            return
        xs = np.array([p[0] for p in pairs])
        ys = np.array([p[1] for p in pairs])
        self.qp_plot.plot(
            xs, ys, pen=pg.mkPen((230, 180, 60), width=1),
            symbol="o" if len(xs) <= 200 else None, symbolSize=4,
            symbolBrush=(230, 180, 60),
        )

    def set_current(self, decode_order: int) -> None:
        self._marker_size.setPos(decode_order)
        self._marker_qp.setPos(decode_order)

    def clear(self) -> None:
        self.set_data([], StreamStatistics(frame_count=0))

    # ------------------------------------------------------------ 交互

    def _on_click(self, event) -> None:
        """点击跳转（FR-035）。"""
        if not self._entries:
            return
        for plot in (self.size_plot, self.qp_plot):
            vb = plot.getViewBox()
            if plot.sceneBoundingRect().contains(event.scenePos()):
                x = vb.mapSceneToView(event.scenePos()).x()
                idx = int(round(x))
                if 0 <= idx < len(self._entries):
                    self.frame_selected.emit(self._entries[idx].decode_order)
                return


def _summary_text(stats: StreamStatistics) -> str:
    """GOP 摘要文本（FR-034）。不可得项显示「不可用」。"""
    g = stats.gop_summary
    parts = [f"共 {stats.frame_count} 帧"]

    if stats.frame_type_counts:
        ratio = stats.type_ratio()
        types = "  ".join(
            f"{k} {v}（{ratio[k]:.0%}）"
            for k, v in sorted(stats.frame_type_counts.items())
        )
        parts.append(types)

    if g.gop_count:
        gop = f"GOP {g.gop_count} 个"
        if g.min_gop_length is not None:
            gop += (
                f"，长度 {g.min_gop_length}–{g.max_gop_length}"
                f"（均 {g.avg_gop_length:.1f}）"
            )
        if g.is_closed_gop is not None:
            gop += "，闭合" if g.is_closed_gop else "，开放"
        if g.max_consecutive_b:
            gop += f"，最长连续 B {g.max_consecutive_b}"
        parts.append(gop)

    if stats.avg_bitrate_bps:
        parts.append(
            f"平均码率 {stats.avg_bitrate_bps / 1000:.0f} kbps"
            f"，峰值 {stats.peak_bitrate_bps / 1000:.0f} kbps"
        )
    else:
        parts.append("码率不可用（帧率未知）")

    if stats.avg_qp is not None:
        parts.append(f"QP {stats.min_qp}–{stats.max_qp}（均 {stats.avg_qp:.1f}）")
    else:
        parts.append("QP 不可用")

    if stats.max_frame_size_bytes:
        parts.append(
            f"最大帧 {stats.max_frame_size_bytes / 1024:.1f} KB"
            f"，平均 {stats.avg_frame_size_bytes / 1024:.1f} KB"
        )
    return "　|　".join(parts)
