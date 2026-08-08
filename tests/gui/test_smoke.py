"""GUI 冒烟（T084）：启动、打开、逐帧浏览、跳转。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")
pytestmark = [pytest.mark.needs_gui, pytest.mark.needs_ffmpeg]


@pytest.fixture
def window(qtbot):
    from video_analyzer.adapters.registry import probe
    from video_analyzer.gui.main_window import MainWindow

    w = MainWindow(registry=probe())
    qtbot.addWidget(w)
    yield w
    w.runner.cancel_current()
    w.runner.wait(3000)


@pytest.fixture
def loaded(window, qtbot, fixture_path):
    window.open_file(fixture_path("basic.mp4"))
    qtbot.waitUntil(lambda: window.session is not None and window.session.index is not None, timeout=20000)
    qtbot.waitUntil(lambda: not window.runner.busy, timeout=20000)
    return window


def test_window_constructs_without_file(window):
    assert window.session is None
    assert window.lbl_frame.text()


def test_all_panels_present(window):
    assert window.thumbnails is not None
    assert window.syntax is not None
    assert window.tools is not None
    assert window.issues is not None
    assert window.picture is not None


def test_open_file_builds_index(loaded):
    assert loaded.session is not None
    assert loaded.session.frame_count == 60


def test_thumbnails_populated(loaded):
    assert len(loaded.thumbnails._entries) == 60


def test_syntax_tree_populated(loaded):
    assert loaded.syntax.model.rowCount() == 60  # 60 个 AU


def test_tools_panel_populated(loaded):
    """工具面板须有内容。

    数实际工具项而非顶层节点数 —— 面板在项数多时按类别分组
    （SC-405），那时顶层是 7 个类别节点而非 20+ 个工具。
    原断言 `topLevelItemCount() >= 20` 绑定了平铺结构这个实现细节。
    """
    from PySide6.QtCore import Qt

    tree = loaded.tools.tree
    count = 0
    for i in range(tree.topLevelItemCount()):
        top = tree.topLevelItem(i)
        if top.data(0, Qt.ItemDataRole.UserRole) is not None:
            count += 1  # 平铺形态
        for j in range(top.childCount()):
            if top.child(j).data(0, Qt.ItemDataRole.UserRole) is not None:
                count += 1  # 分组形态
    assert count >= 20, f"只有 {count} 项工具"


def test_status_bar_shows_frame_info(loaded):
    text = loaded.lbl_frame.text()
    assert "帧" in text
    assert "POC" in text
    assert "QP" in text


def test_step_forward_and_back(loaded, qtbot):
    loaded.step_frame(1)
    qtbot.waitUntil(lambda: loaded.state.current_frame == 1, timeout=5000)
    loaded.step_frame(-1)
    qtbot.waitUntil(lambda: loaded.state.current_frame == 0, timeout=5000)


def test_goto_frame_updates_state(loaded, qtbot):
    loaded.goto_frame(30)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)
    assert loaded.state.current_frame == 30
    assert "30" in loaded.lbl_frame.text()


def test_goto_out_of_range_is_ignored(loaded):
    loaded.goto_frame(9999)
    assert loaded.state.current_frame != 9999
    loaded.goto_frame(-5)
    assert loaded.state.current_frame >= 0


def test_thumbnail_click_navigates(loaded, qtbot):
    loaded.thumbnails.frame_selected.emit(15)
    qtbot.waitUntil(lambda: loaded.state.current_frame == 15, timeout=5000)


def test_picture_shows_frame(loaded, qtbot):
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)
    assert not loaded.picture._base_item.pixmap().isNull(), "画面未显示"


def test_zoom_controls(loaded):
    loaded.picture.zoom_actual()
    assert loaded.picture.scale_factor == pytest.approx(1.0)
    loaded.picture.zoom_in()
    assert loaded.picture.scale_factor > 1.0
    loaded.picture.zoom_out()
    loaded.picture.fit_to_window()
    assert loaded.picture.scale_factor > 0


def test_zoom_supports_8x(loaded):
    """FR-023：至少支持 8 倍放大。"""
    loaded.picture.set_scale(8.0)
    assert loaded.picture.scale_factor == pytest.approx(8.0)


def test_zoom_clamped(loaded):
    from video_analyzer.gui.views.picture_view import MAX_SCALE, MIN_SCALE

    loaded.picture.set_scale(1e6)
    assert loaded.picture.scale_factor == pytest.approx(MAX_SCALE)
    loaded.picture.set_scale(1e-6)
    assert loaded.picture.scale_factor == pytest.approx(MIN_SCALE)


def test_display_order_toggle(loaded, qtbot):
    """FR-022：显示顺序与解码顺序可切换。"""
    loaded.act_display_order.setChecked(True)
    assert loaded.state.display_order is True
    loaded.step_frame(1)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=5000)
    loaded.act_display_order.setChecked(False)
    assert loaded.state.display_order is False


def test_pixel_hover_reports_yuv(loaded, qtbot):
    """FR-024：像素值查询。"""
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)
    loaded.picture.pixel_hovered.emit(100, 100)
    assert loaded.lbl_pixel.text(), "未显示像素值"


def test_open_nonvideo_shows_error_not_crash(window, tmp_path, monkeypatch):
    """打开非视频文件：提示而非崩溃（US1 场景 5）。"""
    from PySide6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *a, **k: shown.append(a[1:])
    )
    bad = tmp_path / "notvideo.txt"
    bad.write_text("hello")
    window.open_file(bad)
    assert shown, "未提示错误"
    assert window.session is None


def test_view_state_roundtrip(loaded):
    """章程 V.3：视图状态可序列化。"""
    from video_analyzer.gui.state import ViewState

    loaded.state.current_frame = 7
    loaded.state.scale = 2.5
    text = loaded.state.to_json()
    restored = ViewState.from_json(text)
    assert restored.current_frame == 7
    assert restored.scale == pytest.approx(2.5)
