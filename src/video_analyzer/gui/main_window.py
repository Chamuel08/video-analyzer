"""主窗口（T074、FR-020/022/025、章程 V）。

**GUI 不含业务逻辑** —— 一切分析都委托给 AnalysisSession，
本文件只做布局、事件转发与展示。

布局（quickstart §4）：缩略图 / 解码图 / 语法树 / 工具 / 统计 / 问题
六个面板，QDockWidget 停靠。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QDockWidget,
    QHBoxLayout,
    QSlider,
    QVBoxLayout,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStatusBar,
    QWidget,
)

from video_analyzer.core.session import AnalysisSession
from video_analyzer.gui.i18n import labels
from video_analyzer.gui.playback import PlaybackController
from video_analyzer.gui.state import ViewState
from video_analyzer.gui.views.block_detail import BlockDetailPanel
from video_analyzer.gui.views.issues_panel import IssuesPanel
from video_analyzer.gui.views.overlay_layer import render_overlays
from video_analyzer.gui.views.picture_view import PictureView
from video_analyzer.gui.views.stats_view import StatsView
from video_analyzer.gui.views.syntax_tree import SyntaxTreePanel
from video_analyzer.gui.views.thumbnail_bar import ThumbnailBar
from video_analyzer.gui.views.tools_panel import ToolsPanel
from video_analyzer.gui.workers import IterWorker, TaskRunner, Worker
from video_analyzer.models import palette
from video_analyzer.models.enums import OverlayKind


class MainWindow(QMainWindow):
    """主窗口。"""

    def __init__(self, registry=None) -> None:
        super().__init__()
        self.setWindowTitle(labels.APP_TITLE)
        self.resize(1500, 950)

        self.session: AnalysisSession | None = None
        self.state = ViewState()
        self.runner = TaskRunner()
        self._registry = registry
        self._syncing_seek = False
        import weakref
        _wr = weakref.ref(self)

        def _req(n, _w=_wr):
            w = _w()
            if w is not None:
                w.goto_frame(n)

        def _cnt(_w=_wr):
            w = _w()
            return w.session.frame_count if (w and w.session) else 0

        def _cur(_w=_wr):
            w = _w()
            return w.state.current_frame if w else 0

        def _chg(_w=_wr):
            w = _w()
            if w is not None:
                w._on_playback_state_changed()

        def _slp(sec, cb, _w=_wr):
            w = _w()
            if w is not None:
                w._sleep_then(sec, cb)

        self.playback = PlaybackController(
            request_frame=_req, frame_count=_cnt, current_frame=_cur,
            on_state_change=_chg, sleep_then=_slp,
        )

        self._build_central()
        self._build_docks()
        self._build_menus()
        self._build_status_bar()
        self._report_capabilities()

    # ------------------------------------------------------------ 构建

    def _build_central(self) -> None:
        self.picture = PictureView(self)
        self.picture.pixel_hovered.connect(self._on_pixel_hovered)
        self.picture.block_clicked.connect(self._on_block_clicked)
        self.picture.scale_changed.connect(self._on_scale_changed)
        central = QWidget(self)
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0,0,0,0)
        lay.addWidget(self.picture, 1)
        bar = QWidget(self); row = QHBoxLayout(bar)
        self.btn_play = QPushButton("▶")
        self.btn_play.clicked.connect(self.playback.toggle)
        row.addWidget(self.btn_play)
        self.seek = QSlider(Qt.Orientation.Horizontal, self)
        self.seek.setTracking(False)
        self.seek.sliderMoved.connect(self._on_seek_preview)
        self.seek.valueChanged.connect(self._on_seek_committed)
        row.addWidget(self.seek, 1)
        self.lbl_position = QLabel("—"); row.addWidget(self.lbl_position)
        lay.addWidget(bar)
        self.setCentralWidget(central)

    def _build_docks(self) -> None:
        # 缩略图条（底部，横向滚动）
        self.thumbnails = ThumbnailBar(self)
        self.thumbnails.frame_selected.connect(self.goto_frame)
        thumb_scroll = QScrollArea(self)
        thumb_scroll.setWidget(self.thumbnails)
        thumb_scroll.setWidgetResizable(False)
        thumb_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        thumb_scroll.setFixedHeight(96)
        self.thumb_dock = self._add_dock(
            labels.PANEL["thumbnails"], thumb_scroll, Qt.DockWidgetArea.BottomDockWidgetArea
        )

        self.syntax = SyntaxTreePanel(self)
        self.syntax.node_selected.connect(self._on_syntax_selected)
        self.syntax_dock = self._add_dock(
            labels.PANEL["syntax"], self.syntax, Qt.DockWidgetArea.RightDockWidgetArea
        )

        self.tools = ToolsPanel(self)
        self.tools_dock = self._add_dock(
            labels.PANEL["tools"], self.tools, Qt.DockWidgetArea.RightDockWidgetArea
        )

        self.blocks_panel = BlockDetailPanel(self)
        self.blocks_dock = self._add_dock(
            labels.PANEL["blocks"], self.blocks_panel, Qt.DockWidgetArea.RightDockWidgetArea
        )

        self.stats = StatsView(self)
        self.stats.frame_selected.connect(self.goto_frame)
        self.stats_dock = self._add_dock(
            labels.PANEL["stats"], self.stats, Qt.DockWidgetArea.BottomDockWidgetArea
        )

        self.issues = IssuesPanel(self)
        self.issues.issue_activated.connect(self._on_issue_activated)
        self.issues_dock = self._add_dock(
            labels.PANEL["issues"], self.issues, Qt.DockWidgetArea.BottomDockWidgetArea
        )

        self.tabifyDockWidget(self.syntax_dock, self.tools_dock)
        self.tabifyDockWidget(self.tools_dock, self.blocks_dock)
        self.syntax_dock.raise_()
        self.tabifyDockWidget(self.thumb_dock, self.stats_dock)
        self.tabifyDockWidget(self.stats_dock, self.issues_dock)
        self.thumb_dock.raise_()

    def _add_dock(self, title: str, widget: QWidget, area) -> QDockWidget:
        dock = QDockWidget(title, self)
        dock.setWidget(widget)
        dock.setObjectName(f"dock_{title}")
        self.addDockWidget(area, dock)
        return dock

    def _build_menus(self) -> None:
        m = labels.MENU
        file_menu = self.menuBar().addMenu(m["file"])

        act_open = QAction(m["open"], self)
        act_open.setShortcut(QKeySequence.StandardKey.Open)
        act_open.triggered.connect(self.open_file_dialog)
        file_menu.addAction(act_open)

        file_menu.addSeparator()
        # 导出动作全部委托给 export/ 的同一实现（章程 V.1：
        # GUI 不得重复业务逻辑）
        self.export_actions = []
        for key, slot in (
            ("export_es", self._export_es),
            ("export_json", self._export_json),
            ("export_csv", self._export_csv),
            ("export_png", self._export_png),
        ):
            act = QAction(m[key], self)
            act.triggered.connect(slot)
            act.setEnabled(False)
            file_menu.addAction(act)
            self.export_actions.append(act)
        self.act_export_es = self.export_actions[0]

        file_menu.addSeparator()
        act_quit = QAction(m["quit"], self)
        act_quit.setShortcut(QKeySequence.StandardKey.Quit)
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_quit)

        view_menu = self.menuBar().addMenu(m["view"])
        for label, slot, shortcut in (
            (m["zoom_in"], self.picture.zoom_in, "Ctrl++"),
            (m["zoom_out"], self.picture.zoom_out, "Ctrl+-"),
            (m["zoom_actual"], self.picture.zoom_actual, "Ctrl+1"),
            (m["zoom_fit"], self.picture.fit_to_window, "Ctrl+0"),
        ):
            act = QAction(label, self)
            act.setShortcut(QKeySequence(shortcut))
            act.triggered.connect(slot)
            view_menu.addAction(act)

        view_menu.addSeparator()
        self.act_display_order = QAction(m["display_order"], self)
        self.act_display_order.setCheckable(True)
        self.act_display_order.toggled.connect(self._on_display_order_toggled)
        view_menu.addAction(self.act_display_order)

        # 叠加层菜单（FR-027/028）
        overlay_menu = self.menuBar().addMenu(m["overlay"])
        self.overlay_actions: dict[OverlayKind, QAction] = {}
        for kind in OverlayKind:
            act = QAction(palette.OVERLAY_LABELS[kind], self)
            act.setCheckable(True)
            act.toggled.connect(self._on_overlay_toggled)
            overlay_menu.addAction(act)
            self.overlay_actions[kind] = act
        overlay_menu.addSeparator()

        # 分量切换（VVC 双树，v0.4 P7）。放叠加层菜单里是因为它改的是
        # 「叠加层画哪棵树」，不是画面本身。非双树流下无效果 ——
        # 此处不按 codec 隐藏（gui 不认识具体标准，章程 V），
        # 取不到色度树时叠加层会如实提示。
        self.act_chroma_tree = QAction("按色度树显示（双树）", self)
        self.act_chroma_tree.setCheckable(True)
        self.act_chroma_tree.setChecked(self.state.show_chroma_tree)
        self.act_chroma_tree.toggled.connect(self._on_chroma_tree_toggled)
        overlay_menu.addAction(self.act_chroma_tree)

        overlay_menu.addSeparator()
        act_clear = QAction("全部关闭", self)
        act_clear.triggered.connect(self._clear_overlays)
        overlay_menu.addAction(act_clear)

        nav_menu = self.menuBar().addMenu("导航")
        for label, delta, key in (
            ("上一帧", -1, "Left"),
            ("下一帧", 1, "Right"),
            ("前进 10 帧", 10, "Shift+Right"),
            ("后退 10 帧", -10, "Shift+Left"),
        ):
            act = QAction(label, self)
            act.setShortcut(QKeySequence(key))
            act.triggered.connect(lambda _=False, d=delta: self.step_frame(d))
            nav_menu.addAction(act)

        help_menu = self.menuBar().addMenu(m["help"])
        act_about = QAction(m["about"], self)
        act_about.triggered.connect(self._show_about)
        help_menu.addAction(act_about)

    def _build_status_bar(self) -> None:
        bar = QStatusBar(self)
        self.setStatusBar(bar)

        self.lbl_frame = QLabel(labels.STATUS["no_file"])
        self.lbl_pixel = QLabel("")
        self.lbl_scale = QLabel("")
        self.lbl_mode = QLabel("")
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(180)
        self.progress.setVisible(False)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(self.runner.cancel_current)

        bar.addWidget(self.lbl_frame, 3)
        bar.addWidget(self.lbl_pixel, 2)
        bar.addWidget(self.lbl_scale, 1)
        bar.addPermanentWidget(self.lbl_mode)
        bar.addPermanentWidget(self.progress)
        bar.addPermanentWidget(self.btn_cancel)

    def _report_capabilities(self) -> None:
        """启动期告知受影响能力（FR-044、SC-011）—— 非阻塞提示。"""
        if self._registry is None:
            return
        missing = self._registry.unavailable()
        if not missing:
            return
        names = "、".join(s.label_zh for s in missing)
        self.lbl_mode.setText(f"⚠ {labels.MSG['capability_degraded']}：{names}")
        self.lbl_mode.setToolTip(
            "\n".join(f"{s.label_zh}：{s.reason_zh}" for s in missing)
        )

    # ------------------------------------------------------------ 打开

    def open_file_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            labels.MENU["open"],
            "",
            "视频文件 (*.mp4 *.mov *.ts *.mkv *.h264 *.264 *.avc);;所有文件 (*)",
        )
        if path:
            self.open_file(Path(path))

    def open_file(self, path: Path) -> None:
        """打开文件：抽 ES（快）→ 后台建索引（慢，带进度）。"""
        self._set_busy(True, labels.STATUS["indexing"])
        try:
            session = AnalysisSession.open(path)
        except Exception as exc:  # noqa: BLE001 — 打开失败要提示而非崩溃
            self._set_busy(False)
            msg = getattr(exc, "message_zh", None) or str(exc)
            QMessageBox.warning(self, labels.MSG["open_failed"], msg)
            return

        self.session = session
        self.state = ViewState(
            source_path=str(path), track_index=session.track.index
        )
        self.playback.stop()
        self.playback.set_fps_from_track(session.track)
        self._on_playback_state_changed()
        self.setWindowTitle(f"{labels.APP_TITLE} — {path.name}")
        for act in self.export_actions:
            act.setEnabled(True)

        worker = IterWorker(
            session.iter_build_index,
            result_getter=lambda: session.require_index(),
        )
        worker.signals.progress.connect(self._on_index_progress)
        worker.signals.finished.connect(self._on_index_finished)
        worker.signals.failed.connect(self._on_task_failed)
        worker.signals.cancelled.connect(self._on_task_cancelled)
        self.runner.submit(worker)

    def _on_index_progress(self, progress) -> None:
        self.progress.setMaximum(max(1, progress.total))
        self.progress.setValue(progress.done)
        self.lbl_mode.setText(f"{progress.stage_zh} {progress.done}/{progress.total}")

    def _on_index_finished(self, index) -> None:
        self._set_busy(False)
        if index is None or self.session is None:
            return

        self.thumbnails.set_entries(list(index.entries))
        self.syntax.set_nals(self.session.nals)
        self._update_stats(index)
        self.issues.set_issues(list(index.issues))

        # 轻量索引下工具识别不可用 —— 明确告知而非静默空白（章程 I.1）
        if index.is_light:
            self.tools.set_tools(None)
            self.lbl_mode.setText(labels.STATUS["light_mode"])
            self.lbl_mode.setToolTip(labels.MSG["tools_unavailable_light"])
        else:
            self.tools.set_tools(self.session.tools())
            self.lbl_mode.setText(labels.STATUS["ready"])

        self.act_display_order.setEnabled(
            all(e.display_order is not None for e in index.entries)
        )
        self._syncing_seek = True
        try:
            self.seek.setMaximum(max(0, self.session.frame_count - 1))
        finally:
            self._syncing_seek = False
        self.goto_frame(0)

    def _update_stats(self, index) -> None:
        """填充统计视图（FR-032–034）。"""
        from video_analyzer.core.statistics import compute_statistics

        stats = compute_statistics(
            index, frame_rate=self.session.track.frame_rate if self.session else None
        )
        self.stats.set_data(list(index.entries), stats)

    def _on_task_failed(self, message: str) -> None:
        self._set_busy(False)
        self.lbl_mode.setText("失败")
        QMessageBox.warning(self, "任务失败", message)

    def _on_task_cancelled(self) -> None:
        self._set_busy(False)
        self.lbl_mode.setText(labels.STATUS["cancelled"])

    def _set_busy(self, busy: bool, text: str = "") -> None:
        self.progress.setVisible(busy)
        self.btn_cancel.setVisible(busy)
        if busy:
            self.progress.setRange(0, 0)
            self.lbl_mode.setText(text)

    # ------------------------------------------------------------ 导航

    def _sleep_then(self, seconds: float, callback) -> None:
        """在 worker 线程等待 `seconds`，然后回主线程执行 `callback`。

        播放的节拍源。用 worker 而非 QTimer —— 后者在本环境下会让既有
        GUI 测试段错误（见 `playback._schedule` 的说明）。

        ⚠️ `Worker` 会给函数传 `cancel=` 关键字参数，故这里**必须收下**
        （`**_kw`）。不收会抛 TypeError → 走 `failed` 信号而非
        `finished`，表现为「播放不推进」且毫无报错 —— 实测踩过。
        """
        import time as _t

        def _wait(*, cancel=None, **_kw):
            # 分段睡以便及时响应取消（关窗时 runner 会 cancel）
            step = 0.02
            waited = 0.0
            while waited < seconds:
                if cancel is not None and cancel.cancelled:
                    return
                _t.sleep(min(step, seconds - waited))
                waited += step

        worker = Worker(_wait)
        worker.signals.finished.connect(lambda _r: callback())
        self.runner.submit(worker)

    def _on_playback_state_changed(self) -> None:
        self.btn_play.setText("⏸" if self.playback.state.playing else "▶")
        self._update_position_label()

    def _position_text(self, frame_no: int) -> str:
        total = self.session.frame_count if self.session else 0
        if total <= 0:
            return "—"
        st = self.playback.state
        fps = f"{st.fps:.4g}fps"
        if st.fps_is_fallback:
            # 如实标注这是回退值，不谎称是流的帧率（章程 I.1）
            fps += "?"
        actual = st.actual_fps
        if st.playing and actual is not None and st.keeping_up is False:
            fps += f" → 实测 {actual:.3g}"
        return f"第 {frame_no + 1} / {total} 帧　{fps}"

    def _update_position_label(self) -> None:
        self.lbl_position.setText(self._position_text(self.state.current_frame))

    def _on_seek_preview(self, value: int) -> None:
        """拖动中只更新标签，不解码 —— 连续解码会让拖动卡死。"""
        self.lbl_position.setText(self._position_text(value))

    def _on_seek_committed(self, value: int) -> None:
        if getattr(self, "_syncing_seek", False):
            return
        if self.session and value != self.state.current_frame:
            self.goto_frame(value)

    def goto_frame(self, decode_order: int) -> None:
        """跳转到指定帧（解码序号）。解码在后台线程执行。"""
        if self.session is None or self.session.index is None:
            return
        total = self.session.frame_count
        if not (0 <= decode_order < total):
            return

        self.state.current_frame = decode_order
        self._syncing_seek = True
        try:
            self.seek.setValue(decode_order)
        finally:
            self._syncing_seek = False
        self._update_position_label()
        self.thumbnails.set_current(decode_order)
        self.stats.set_current(decode_order)
        self._update_frame_label(decode_order)
        # 先清旧叠加层 —— 否则上一帧的叠加会短暂错配到新帧画面上
        self.picture.set_overlay(None)
        self.blocks_panel.clear_block()

        worker = Worker(self.session.frame, decode_order)
        worker.signals.finished.connect(self._on_frame_decoded)
        worker.signals.failed.connect(self._on_task_failed)
        self.runner.submit(worker)

    def step_frame(self, delta: int) -> None:
        if self.session is None or self.session.index is None:
            return
        # 手动步进即接管 —— 否则播放循环会立刻抢走帧，按键像没反应
        self.playback.pause()
        if self.state.display_order:
            # 按显示顺序步进：先转到显示序，加减后再转回解码序
            index = self.session.require_index()
            cur = index.entry(self.state.current_frame)
            if cur is not None and cur.display_order is not None:
                target = index.by_display_order(cur.display_order + delta)
                if target is not None:
                    self.goto_frame(target.decode_order)
                    return
        self.goto_frame(self.state.current_frame + delta)

    def _on_frame_decoded(self, frame) -> None:
        if frame is None:
            return
        if not frame.ok:
            # 解码失败：清画面并标注，语法层信息保持可见（FR-025、章程 II.2）
            self.picture.clear()
            self.lbl_pixel.setText(
                f"⚠ {labels.MSG['decode_failed']}：{frame.error_zh}"
            )
            return
        self.picture.set_frame(frame)
        self.lbl_pixel.setText("")
        self._refresh_overlays()
        self._prefetch_blocks(frame.decode_order)
        self.playback.report_frame_shown()

    def _prefetch_blocks(self, frame_no: int) -> None:
        """后台预取逐块数据，供悬停提示使用。

        悬停是高频事件，不能在事件里触发提取（会卡死拖动）。
        故切帧后主动预取一次填进缓存。若叠加层已开启则跳过 ——
        叠加层构造本身就会填缓存，不必重复提取。
        """
        if self.session is None:
            return
        if any(a.isChecked() for a in self.overlay_actions.values()):
            return
        if frame_no in self.session._block_cache:
            return

        worker = Worker(self.session.blocks, frame_no)
        # 预取失败无需提示 —— 悬停会退化为只显示宏块坐标
        worker.signals.finished.connect(lambda _: self._on_blocks_prefetched())
        self.runner.submit(worker)

    def _on_blocks_prefetched(self) -> None:
        """预取完成后刷新一次悬停提示（若鼠标仍在画面上）。"""
        pos = self.picture.mapFromGlobal(self.cursor().pos())
        if self.picture.rect().contains(pos):
            image_pos = self.picture._image_pos(pos)
            if image_pos:
                self._on_pixel_hovered(*image_pos)

    def _update_frame_label(self, decode_order: int) -> None:
        """状态栏帧信息（FR-020）。不可得字段显示「-」而非 0。"""
        if self.session is None or self.session.index is None:
            return
        entry = self.session.require_index().entry(decode_order)
        if entry is None:
            return
        s = labels.STATUS
        disp = "-" if entry.display_order is None else entry.display_order
        poc = "-" if entry.poc is None else entry.poc
        qp = "-" if entry.slice_qp is None else f"{entry.slice_qp:.1f}"
        idr = f" {s['idr']}" if entry.is_idr else ""
        self.lbl_frame.setText(
            f"{s['frame']} {decode_order}/{self.session.frame_count - 1}"
            f"（显示序 {disp}）  {s['poc']} {poc}  "
            f"{s['type']} {entry.frame_type.value}{idr}  "
            f"{s['size']} {labels.format_bytes(entry.size_bytes)}  "
            f"{s['qp']} {qp}  {s['slices']} {entry.slice_count}"
        )

    def _on_display_order_toggled(self, enabled: bool) -> None:
        self.state.display_order = enabled
        self.thumbnails.set_display_order(enabled)

    # ------------------------------------------------------------ 交互

    def _on_pixel_hovered(self, x: int, y: int) -> None:
        """状态栏显示光标处的像素值与所在宏块信息。

        宏块信息只用**已缓存**的逐块数据 —— 悬停是高频事件（每次鼠标移动
        都触发），不能在这里触发解码或 side data 提取，否则拖动鼠标会卡死。
        未缓存时只显示宏块坐标（那是纯几何计算，不需要数据）。
        """
        if self.session is None or self.session.index is None:
            return
        parts: list[str] = [f"({x}, {y})"]

        frame = self.session._frame_cache.get(self.state.current_frame)
        if frame is not None and frame.ok:
            yuv = frame.pixel_yuv(x, y)
            if yuv is not None:
                parts.append(f"Y={yuv[0]} U={yuv[1]} V={yuv[2]}")

        parts.append(self._block_hint(x, y))
        self.lbl_pixel.setText("　".join(p for p in parts if p))

    def _block_hint(self, x: int, y: int) -> str:
        """光标所在宏块的描述。

        宏块坐标与地址是纯几何量，任何时候都能算；
        类型/QP/MV 需要逐块数据，仅在已缓存时显示（避免悬停触发提取）。
        """
        entry = self.session.require_index().entry(self.state.current_frame)
        if entry is None:
            return ""

        width, height = self.session._dimensions(entry)
        if not width:
            return ""

        size = 16  # H.264 宏块；后续标准为 CTU/superblock，尺寸从 SPS 取
        mb_x, mb_y = x // size, y // size
        mb_w = (width + size - 1) // size
        addr = mb_y * mb_w + mb_x
        base = f"宏块 ({mb_x}, {mb_y}) 地址 {addr}"

        cached = self.session._block_cache.get(self.state.current_frame)
        if cached is None or not cached.ok:
            return base

        block = cached.block_at(x, y)
        if block is None:
            return base

        extra = [labels.mb_type_label(block.mb_type)]
        if block.qp is not None:
            extra.append(f"QP {block.qp}")
        if block.slice_index is not None:
            extra.append(f"切片 {block.slice_index}")
        if block.motion_vectors:
            mv = block.motion_vectors[0]
            arrow = "→" if mv.list_idx == 0 else "←"
            extra.append(
                f"MV{arrow}({mv.pixel_dx:+.2f}, {mv.pixel_dy:+.2f})"
            )
        return f"{base}　{' '.join(extra)}"

    def _on_block_clicked(self, x: int, y: int) -> None:
        """点击宏块显示详情（FR-030）。

        用坐标反算宏块索引，不做 item 命中测试 —— 叠加层是整张 QImage，
        没有逐块 item 可命中（plan 风险表）。
        """
        self._on_pixel_hovered(x, y)
        if self.session is None or self.session.index is None:
            return
        blocks = self.session.blocks(self.state.current_frame)
        if not blocks.ok:
            self.blocks_panel.show_block(
                None,
                reason_zh=f"{labels.MSG['blocks_unavailable']}："
                f"{blocks.unavailable_reason_zh}",
            )
            return
        self.blocks_panel.show_block(blocks.block_at(x, y))
        self.blocks_dock.raise_()

    # ------------------------------------------------------------ 叠加层

    def _on_overlay_toggled(self, _checked: bool) -> None:
        self.state.overlays = [
            kind.value
            for kind, act in self.overlay_actions.items()
            if act.isChecked()
        ]
        self._refresh_overlays()

    def _on_chroma_tree_toggled(self, checked: bool) -> None:
        self.state.show_chroma_tree = checked
        self._refresh_overlays()

    def _clear_overlays(self) -> None:
        for act in self.overlay_actions.values():
            act.setChecked(False)

    def _refresh_overlays(self) -> None:
        """重建当前帧的叠加层。在后台线程构造，UI 线程只做贴图。"""
        if self.session is None or self.session.index is None:
            self.picture.set_overlay(None)
            return
        kinds = [
            kind for kind, act in self.overlay_actions.items() if act.isChecked()
        ]
        if not kinds:
            self.picture.set_overlay(None)
            return

        frame_no = self.state.current_frame
        worker = Worker(self._build_overlay_image, frame_no, kinds)
        worker.signals.finished.connect(self._on_overlay_ready)
        worker.signals.failed.connect(self._on_task_failed)
        self.runner.submit(worker)

    def _build_overlay_image(self, frame_no: int, kinds, *, cancel=None):
        """在 worker 线程构造叠加图。返回 (帧号, QImage|None, 提示文本)。

        **不同叠加层的数据来源可能不同**（GPM 要另一条 trace 通道、
        色度树是独立的划分），故按 kind 逐个取而非统一取一份。
        session 负责按能力分发，此处不判断 codec（章程 V）。
        """
        session = self.session
        if session is None:
            return (frame_no, None, "")

        # 分量切换：选了色度就整幅按色度树画（双树时两棵树几何不同，
        # 同屏叠会互相遮盖 —— plan 的风险表倾向分量切换而非同屏）
        if self.state.show_chroma_tree:
            base = session.chroma_blocks(frame_no)
        else:
            base = session.blocks(frame_no, cancel=cancel)
        if not base.ok:
            return (
                frame_no,
                None,
                f"{labels.MSG['blocks_unavailable']}：{base.unavailable_reason_zh}",
            )
        from video_analyzer.core.overlay_builder import build_overlay

        overlays = []
        for k in kinds:
            blocks = base
            if not self.state.show_chroma_tree:
                got = session.blocks_for_overlay(frame_no, k)
                # 取不到就退回主数据 —— 该 kind 自然产不出图元，
                # 不该因此让整幅叠加层失败
                if got.ok:
                    blocks = got
            overlays.append(
                build_overlay(k, blocks, opacity=self.state.overlay_opacity)
            )
        entry = session.require_index().entry(frame_no)
        width, height = session._dimensions(entry) if entry else (0, 0)
        image = render_overlays(overlays, width or 0, height or 0)
        return (frame_no, image, "")

    def _on_overlay_ready(self, result) -> None:
        if result is None:
            return
        frame_no, image, note = result
        # 用户可能已切帧 —— 丢弃过期结果
        if frame_no != self.state.current_frame:
            return
        self.picture.set_overlay(image)
        if note:
            self.lbl_mode.setText(note)

    def _on_scale_changed(self, scale: float) -> None:
        self.state.scale = scale
        self.lbl_scale.setText(f"{scale * 100:.0f}%")

    def _on_syntax_selected(self, row) -> None:
        if row is None:
            return
        self.state.selected_nal = getattr(row, "nal_index", None)

    def _on_issue_activated(self, issue) -> None:
        """双击问题跳转到对应帧（FR-011 的价值落点）。"""
        if self.session is None or self.session.index is None:
            return
        if issue.frame_number is not None:
            self.goto_frame(issue.frame_number)
            return
        if issue.nal_index is not None:
            index = self.session.require_index()
            for entry in index.entries:
                if issue.nal_index in entry.nal_indices:
                    self.goto_frame(entry.decode_order)
                    return

    # ------------------------------------------------------------ 导出

    def _export_es(self) -> None:
        if self.session is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, labels.MENU["export_es"], f"{self.session.source.path.stem}.h264"
        )
        if not path:
            return
        try:
            Path(path).write_bytes(self.session.es.read_bytes())
        except OSError as exc:
            QMessageBox.warning(self, labels.MSG["export_failed"], str(exc))
            return
        self.statusBar().showMessage(f"{labels.MSG['export_done']}：{path}", 4000)

    def _export_json(self) -> None:
        """导出分析 JSON（FR-037）—— 调用 export/ 的同一实现。"""
        from video_analyzer.export.json_export import write_report

        self._export_via(
            write_report,
            labels.MENU["export_json"],
            f"{self._basename()}_analysis.json",
        )

    def _export_csv(self) -> None:
        """导出逐块统计 CSV（FR-038）。"""
        from video_analyzer.export.yuview_csv import write_csv

        self._export_via(
            write_csv, labels.MENU["export_csv"], f"{self._basename()}_stats.csv"
        )

    def _export_png(self) -> None:
        """导出当前帧 PNG（含叠加层，FR-039）。"""
        from video_analyzer.export.png_export import export_frame_png

        if self.session is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            labels.MENU["export_png"],
            f"{self._basename()}_frame{self.state.current_frame}.png",
        )
        if not path:
            return
        frame = self.session.frame(self.state.current_frame)
        if not frame.ok:
            QMessageBox.warning(
                self, labels.MSG["export_failed"], labels.MSG["decode_failed"]
            )
            return
        kinds = [k for k, a in self.overlay_actions.items() if a.isChecked()]
        overlays = [
            self.session.overlay(
                self.state.current_frame, k, opacity=self.state.overlay_opacity
            )
            for k in kinds
        ]
        self._finish_export(export_frame_png, frame, Path(path), overlays)

    def _basename(self) -> str:
        return self.session.source.path.stem if self.session else "output"

    def _export_via(self, fn, title: str, default_name: str) -> None:
        """通用导出流程：选路径 → 后台执行 → 状态栏反馈。"""
        if self.session is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, title, default_name)
        if path:
            self._finish_export(fn, self.session, Path(path))

    def _finish_export(self, fn, *args) -> None:
        """在 worker 线程执行导出，避免大文件写出卡住 UI（章程 V.2）。"""

        def _run(*a, cancel=None):
            return fn(*a)

        worker = Worker(_run, *args)
        worker.signals.finished.connect(
            lambda p: self.statusBar().showMessage(
                f"{labels.MSG['export_done']}：{p}", 5000
            )
        )
        worker.signals.failed.connect(
            lambda m: QMessageBox.warning(self, labels.MSG["export_failed"], m)
        )
        self._set_busy(True, "导出中…")
        worker.signals.finished.connect(lambda _: self._set_busy(False))
        worker.signals.failed.connect(lambda _: self._set_busy(False))
        self.runner.submit(worker)

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            labels.MENU["about"],
            f"{labels.APP_TITLE}\n\n"
            "码流可视化分析工具 v0.1\n"
            "语法树 / 逐帧解码图 / 编码工具识别",
        )

    def closeEvent(self, event) -> None:
        self.runner.cancel_current()
        self.runner.wait(2000)
        # 窗口关闭后 worker 的信号已无人接收，runner 的记账不会再被销账。
        # 在此明确清账，避免残余使 busy 恒真。
        self.runner.clear()
        super().closeEvent(event)
