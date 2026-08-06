"""统计视图与主视图联动（T107、FR-035/036）。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")
pytestmark = pytest.mark.needs_gui


@pytest.fixture
def loaded(qtbot, fixture_path):
    from video_analyzer.adapters.registry import probe
    from video_analyzer.gui.main_window import MainWindow

    w = MainWindow(registry=probe())
    qtbot.addWidget(w)
    w.open_file(fixture_path("basic.mp4"))
    qtbot.waitUntil(
        lambda: w.session is not None and w.session.index is not None, timeout=20000
    )
    qtbot.waitUntil(lambda: not w.runner.busy, timeout=20000)
    yield w
    w.runner.cancel_current()
    w.runner.wait(3000)


@pytest.mark.needs_ffmpeg
def test_summary_populated(loaded):
    text = loaded.stats.summary.text()
    assert "60 帧" in text
    assert "GOP" in text
    assert "码率" in text


@pytest.mark.needs_ffmpeg
def test_gop_structure_in_summary(loaded):
    """FR-034：GOP 长度分布可见。"""
    text = loaded.stats.summary.text()
    assert "4 个" in text  # 4 个 GOP
    assert "15" in text  # GOP 长度


@pytest.mark.needs_ffmpeg
def test_frame_type_ratio_in_summary(loaded):
    text = loaded.stats.summary.text()
    for t in ("I", "P", "B"):
        assert t in text
    assert "%" in text


@pytest.mark.needs_ffmpeg
def test_click_jumps_to_frame(loaded, qtbot):
    """FR-035：统计图点击跳转，与主视图同步。"""
    loaded.stats.frame_selected.emit(30)
    qtbot.waitUntil(lambda: loaded.state.current_frame == 30, timeout=5000)
    assert "30" in loaded.lbl_frame.text()


@pytest.mark.needs_ffmpeg
def test_marker_follows_current_frame(loaded, qtbot):
    """当前帧游标必须同步 —— 否则用户看不出自己在哪。"""
    loaded.goto_frame(20)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)
    assert loaded.stats._marker_size.value() == pytest.approx(20)
    assert loaded.stats._marker_qp.value() == pytest.approx(20)


@pytest.mark.needs_ffmpeg
def test_x_axes_linked(loaded):
    """两图横轴联动（FR-036）。"""
    loaded.stats.size_plot.setXRange(10, 20, padding=0)
    qp_range = loaded.stats.qp_plot.getViewBox().viewRange()[0]
    assert qp_range[0] == pytest.approx(10, abs=1)
    assert qp_range[1] == pytest.approx(20, abs=1)


@pytest.mark.needs_ffmpeg
def test_bar_mode_for_small_stream(loaded):
    """小流用柱状图（按帧类型着色）。"""
    import pyqtgraph as pg

    bars = [
        i for i in loaded.stats.size_plot.items()
        if isinstance(i, pg.BarGraphItem)
    ]
    assert bars, "小流应使用柱状图"
    assert len(bars) == 3, f"应按 I/P/B 分 3 组，实际 {len(bars)}"


def test_large_stream_uses_curve_mode(qtbot):
    """万帧流改用填充曲线 —— 柱状图在该规模下过慢（FR-036）。"""
    import pyqtgraph as pg

    from video_analyzer.core.index_builder import StreamIndex
    from video_analyzer.core.statistics import compute_statistics
    from video_analyzer.gui.views.stats_view import BAR_MODE_MAX_FRAMES, StatsView
    from video_analyzer.models.enums import FrameType
    from video_analyzer.models.frame import FrameIndexEntry

    n = BAR_MODE_MAX_FRAMES + 500
    entries = [
        FrameIndexEntry(
            decode_order=i,
            display_order=i,
            frame_type=FrameType.I if i % 30 == 0 else FrameType.P,
            is_idr=(i % 30 == 0),
            byte_offset=i * 100,
            size_bytes=1000 + (i % 50) * 20,
            slice_qp=28.0,
        )
        for i in range(n)
    ]
    index = StreamIndex(entries=tuple(entries))
    view = StatsView()
    qtbot.addWidget(view)
    view.set_data(list(entries), compute_statistics(index))

    bars = [i for i in view.size_plot.items() if isinstance(i, pg.BarGraphItem)]
    assert not bars, "万帧流不应使用柱状图"
    assert view.size_plot.listDataItems(), "应有曲线数据项"


def test_light_index_shows_qp_unavailable(qtbot):
    """轻量索引下 QP 全缺 —— 显式提示而非画空图（章程 I.1）。"""
    import pyqtgraph as pg

    from video_analyzer.core.index_builder import StreamIndex
    from video_analyzer.core.statistics import compute_statistics
    from video_analyzer.gui.views.stats_view import StatsView
    from video_analyzer.models.enums import FrameType
    from video_analyzer.models.frame import FrameIndexEntry

    entries = [
        FrameIndexEntry(
            decode_order=i, frame_type=FrameType.P, byte_offset=0,
            size_bytes=1000, slice_qp=None,
        )
        for i in range(10)
    ]
    view = StatsView()
    qtbot.addWidget(view)
    view.set_data(entries, compute_statistics(StreamIndex(entries=tuple(entries))))

    texts = [i for i in view.qp_plot.items() if isinstance(i, pg.TextItem)]
    assert texts, "QP 不可用时应显示说明文字"
    assert "不可用" in texts[0].toPlainText()


def test_empty_data_does_not_crash(qtbot):
    from video_analyzer.gui.views.stats_view import StatsView

    view = StatsView()
    qtbot.addWidget(view)
    view.clear()
    assert "未打开" in view.summary.text()
