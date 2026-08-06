"""叠加层在 GUI 中的集成（T091–T094、FR-028/030/031）。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")
pytestmark = [pytest.mark.needs_gui, pytest.mark.needs_ffmpeg]

from video_analyzer.models.enums import OverlayKind  # noqa: E402


@pytest.fixture
def loaded(qtbot, fixture_path):
    from video_analyzer.adapters.registry import probe
    from video_analyzer.gui.main_window import MainWindow

    w = MainWindow(registry=probe())
    qtbot.addWidget(w)
    w.open_file(fixture_path("basic.mp4"))
    qtbot.waitUntil(lambda: w.session is not None and w.session.index is not None, timeout=20000)
    qtbot.waitUntil(lambda: not w.runner.busy, timeout=20000)
    w.goto_frame(3)
    qtbot.waitUntil(lambda: not w.runner.busy, timeout=10000)
    yield w
    w.runner.cancel_current()
    w.runner.wait(3000)


def test_overlay_menu_has_all_kinds(loaded):
    assert set(loaded.overlay_actions) == set(OverlayKind)


@pytest.mark.parametrize(
    "kind",
    [OverlayKind.MB_TYPE, OverlayKind.QP_HEATMAP, OverlayKind.MOTION_VECTOR,
     OverlayKind.MB_PARTITION],
)
def test_enabling_overlay_renders_image(kind, loaded, qtbot):
    loaded.overlay_actions[kind].setChecked(True)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)
    qtbot.waitUntil(
        lambda: not loaded.picture._overlay_item.pixmap().isNull(), timeout=5000
    )


def test_multiple_overlays_compose(loaded, qtbot):
    """FR-028：多层可同时开启。"""
    loaded.overlay_actions[OverlayKind.MB_TYPE].setChecked(True)
    loaded.overlay_actions[OverlayKind.MOTION_VECTOR].setChecked(True)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)
    assert set(loaded.state.overlays) == {"mb_type", "motion_vector"}
    assert not loaded.picture._overlay_item.pixmap().isNull()


def test_disabling_all_overlays_clears_image(loaded, qtbot):
    loaded.overlay_actions[OverlayKind.MB_TYPE].setChecked(True)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)
    loaded._clear_overlays()
    qtbot.waitUntil(
        lambda: loaded.picture._overlay_item.pixmap().isNull(), timeout=5000
    )
    assert loaded.state.overlays == []


def test_overlay_cleared_on_frame_change(loaded, qtbot):
    """切帧时先清旧叠加 —— 否则上一帧的叠加会错配到新帧画面上。

    这是个真实的视觉 bug：叠加层与画面不同步时，用户会以为
    某个宏块的 MV 指向错了。
    """
    loaded.overlay_actions[OverlayKind.MB_TYPE].setChecked(True)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)
    loaded.goto_frame(20)
    # 切帧瞬间叠加层应被清空（随后异步重建）
    assert loaded.picture._overlay_item.pixmap().isNull()


def test_block_click_populates_detail_panel(loaded, qtbot):
    """FR-030：点击宏块显示详情。"""
    loaded.picture.block_clicked.emit(100, 100)
    qtbot.waitUntil(lambda: loaded.blocks_panel.rowCount() > 5, timeout=5000)
    labels_col = [
        loaded.blocks_panel.item(r, 0).text()
        for r in range(loaded.blocks_panel.rowCount())
    ]
    assert "位置" in labels_col
    assert "QP" in labels_col
    assert "QP 粒度" in labels_col


def test_block_detail_shows_unavailable_not_zero(loaded, qtbot):
    """章程 I.1：不可得字段显示「不可用」而非 0。"""
    loaded.picture.block_clicked.emit(100, 100)
    qtbot.waitUntil(lambda: loaded.blocks_panel.rowCount() > 5, timeout=5000)
    rows = {
        loaded.blocks_panel.item(r, 0).text(): loaded.blocks_panel.item(r, 1).text()
        for r in range(loaded.blocks_panel.rowCount())
    }
    # side data 不含 mb_type_raw 与 CBP
    assert rows["原始 mb_type"] == "不可用"
    assert rows["CBP"] == "不可用"
    # 但 QP 是块级真值
    assert rows["QP"] != "不可用"
    assert rows["QP 粒度"] == "块级"


def test_block_detail_cleared_on_frame_change(loaded, qtbot):
    loaded.picture.block_clicked.emit(100, 100)
    qtbot.waitUntil(lambda: loaded.blocks_panel.rowCount() > 5, timeout=5000)
    loaded.goto_frame(21)
    assert loaded.blocks_panel.rowCount() == 0


def test_click_outside_frame_is_safe(loaded, qtbot):
    """越界坐标不应崩溃。"""
    loaded.picture.block_clicked.emit(99999, 99999)
    qtbot.wait(200)


def test_overlay_state_serializable(loaded, qtbot):
    """章程 V.3：叠加层组合可序列化。"""
    from video_analyzer.gui.state import ViewState

    loaded.overlay_actions[OverlayKind.QP_HEATMAP].setChecked(True)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)
    restored = ViewState.from_json(loaded.state.to_json())
    assert OverlayKind.QP_HEATMAP in restored.enabled_overlays()


def test_unknown_overlay_in_state_ignored():
    """版本升级后未知叠加层名应静默忽略，不崩溃。"""
    from video_analyzer.gui.state import ViewState

    st = ViewState(overlays=["mb_type", "future_overlay_kind"])
    kinds = st.enabled_overlays()
    assert OverlayKind.MB_TYPE in kinds
    assert len(kinds) == 1


# ---------------------------------------- 悬停提示（宏块信息）


def test_hover_shows_macroblock_coordinates(loaded, qtbot):
    """悬停必须显示所在宏块的坐标与地址 —— 纯几何量，任何时候都可得。"""
    loaded.picture.pixel_hovered.emit(100, 100)
    text = loaded.lbl_pixel.text()
    assert "宏块 (6, 6)" in text, text
    assert "地址 246" in text, text  # 6*40 + 6


def test_hover_shows_pixel_values(loaded, qtbot):
    """FR-024：像素 YUV 值。"""
    loaded.picture.pixel_hovered.emit(100, 100)
    text = loaded.lbl_pixel.text()
    assert "Y=" in text and "U=" in text and "V=" in text


def test_hover_shows_block_data_when_cached(loaded, qtbot):
    """逐块数据已缓存时，悬停还应显示类型/QP/MV。"""
    loaded.session.blocks(loaded.state.current_frame)  # 填缓存
    loaded.picture.pixel_hovered.emit(200, 200)
    text = loaded.lbl_pixel.text()
    assert "QP" in text, text
    assert "帧间" in text or "帧内" in text or "跳过" in text, text


def test_hover_degrades_without_cached_blocks(loaded, qtbot):
    """未缓存时只显示坐标 —— 不在悬停事件里触发提取（会卡死拖动）。"""
    loaded.session._block_cache.clear()
    loaded.picture.pixel_hovered.emit(100, 100)
    text = loaded.lbl_pixel.text()
    assert "宏块" in text
    # 缓存空时不应有 QP（说明没触发提取）
    assert loaded.state.current_frame not in loaded.session._block_cache


def test_hover_at_frame_edges(loaded, qtbot):
    """边界坐标不应算错宏块。"""
    loaded.picture.pixel_hovered.emit(0, 0)
    assert "宏块 (0, 0)" in loaded.lbl_pixel.text()
    loaded.picture.pixel_hovered.emit(639, 479)
    text = loaded.lbl_pixel.text()
    assert "宏块 (39, 29)" in text
    assert "地址 1199" in text  # 29*40 + 39


def test_hover_box_aligns_to_block_grid(loaded):
    """高亮框须对齐到 16 像素网格，而非跟随光标像素。"""
    loaded.picture._update_hover_box(100, 100)
    r = loaded.picture._hover_box.rect()
    assert (r.x(), r.y()) == (96, 96)
    assert (r.width(), r.height()) == (16, 16)
    assert loaded.picture._hover_box.isVisible()


def test_hover_box_hidden_on_leave(loaded):
    loaded.picture._update_hover_box(100, 100)
    assert loaded.picture._hover_box.isVisible()
    loaded.picture.clear()
    assert not loaded.picture._hover_box.isVisible()


def test_block_size_configurable_for_future_codecs(loaded):
    """后续标准的 CTU/superblock 尺寸不同（HEVC 可达 64，AV1 可达 128）。"""
    loaded.picture.set_block_size(64)
    loaded.picture._update_hover_box(100, 100)
    r = loaded.picture._hover_box.rect()
    assert (r.x(), r.y()) == (64, 64)
    assert r.width() == 64
    loaded.picture.set_block_size(16)
