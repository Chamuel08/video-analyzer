"""GUI 导出菜单（T113、章程 V.1）。

核心断言：**GUI 不重复业务逻辑** —— 导出动作调用的是 export/ 的
同一函数，与 CLI 走同一通路。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytestmark = [pytest.mark.needs_gui, pytest.mark.needs_ffmpeg]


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


def test_export_actions_disabled_before_open(qtbot):
    from video_analyzer.adapters.registry import probe
    from video_analyzer.gui.main_window import MainWindow

    w = MainWindow(registry=probe())
    qtbot.addWidget(w)
    assert all(not a.isEnabled() for a in w.export_actions)


def test_export_actions_enabled_after_open(loaded):
    assert all(a.isEnabled() for a in loaded.export_actions)


def test_export_menu_has_four_items(loaded):
    texts = [a.text() for a in loaded.export_actions]
    assert len(texts) == 4
    assert any("ES" in t for t in texts)
    assert any("JSON" in t for t in texts)
    assert any("CSV" in t for t in texts)
    assert any("PNG" in t for t in texts)


def test_json_export_via_gui_matches_cli_implementation(loaded, qtbot, tmp_path):
    """GUI 导出的 JSON 与 CLI 走同一实现，内容应一致（章程 V.1）。"""
    from video_analyzer.export.json_export import build_report, write_report

    out = tmp_path / "gui.json"
    loaded._finish_export(write_report, loaded.session, out)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=20000)
    assert out.exists()

    gui_data = json.loads(out.read_text())
    direct = build_report(loaded.session)
    # generated_at 会不同，其余应一致
    for key in ("media_source", "frame_index", "statistics", "coding_tools"):
        assert gui_data[key] == direct[key], f"{key} 不一致"


def test_csv_export_via_gui(loaded, qtbot, tmp_path):
    from video_analyzer.export.yuview_csv import write_csv

    out = tmp_path / "gui_stats.csv"
    loaded._finish_export(
        lambda s, p: write_csv(s, p, frames=[0, 1]), loaded.session, out
    )
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=20000)
    assert out.exists()
    text = out.read_text()
    assert text.startswith("%;syntax-version;")


def test_png_export_with_overlays(loaded, qtbot, tmp_path):
    """FR-039：导出含叠加层的当前帧。"""
    from video_analyzer.export.png_export import export_frame_png
    from video_analyzer.models.enums import OverlayKind

    loaded.goto_frame(3)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)
    loaded.overlay_actions[OverlayKind.MB_TYPE].setChecked(True)
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=10000)

    frame = loaded.session.frame(3)
    overlays = [loaded.session.overlay(3, OverlayKind.MB_TYPE)]
    out = tmp_path / "frame.png"
    export_frame_png(frame, out, overlays)
    assert out.exists()
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_es_export_via_gui(loaded, qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    out = tmp_path / "exported.h264"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), "")
    )
    loaded._export_es()
    assert out.exists()
    assert out.read_bytes() == loaded.session.es.read_bytes()


def test_export_failure_shows_message(loaded, qtbot, monkeypatch):
    """导出失败要提示而非静默。"""
    from PySide6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a))

    def _boom(*_a, **_k):
        raise OSError("磁盘已满")

    loaded._finish_export(_boom, loaded.session, Path("/tmp/x"))
    qtbot.waitUntil(lambda: bool(shown), timeout=10000)


def test_export_runs_off_ui_thread(loaded, qtbot, tmp_path):
    """章程 V.2：大文件导出不能卡住 UI。"""
    import time

    from video_analyzer.export.json_export import write_report

    t = time.monotonic()
    loaded._finish_export(write_report, loaded.session, tmp_path / "a.json")
    elapsed = time.monotonic() - t
    assert elapsed < 0.5, f"_finish_export 阻塞了 {elapsed:.2f}s"
    qtbot.waitUntil(lambda: not loaded.runner.busy, timeout=20000)
