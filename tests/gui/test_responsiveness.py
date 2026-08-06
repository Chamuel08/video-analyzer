"""UI 响应性与降级启动（T085/T086、SC-010/011）。"""

from __future__ import annotations

import time

import pytest

pytest.importorskip("PySide6")
pytestmark = pytest.mark.needs_gui


@pytest.fixture
def window(qtbot):
    from video_analyzer.adapters.registry import probe
    from video_analyzer.gui.main_window import MainWindow

    w = MainWindow(registry=probe())
    qtbot.addWidget(w)
    yield w
    w.runner.cancel_current()
    w.runner.wait(3000)


# ------------------------------------------------------- SC-010 响应性


@pytest.mark.needs_ffmpeg
def test_event_loop_stays_responsive_during_indexing(window, qtbot, fixture_path):
    """索引期间事件循环延迟 ≤ 200ms（SC-010）。

    做法：索引进行中反复处理事件并计时。若解析跑在 UI 线程上，
    单次 processEvents 会被阻塞很久。
    """
    from PySide6.QtWidgets import QApplication

    window.open_file(fixture_path("basic.mp4"))

    worst = 0.0
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and window.runner.busy:
        t = time.monotonic()
        QApplication.processEvents()
        worst = max(worst, time.monotonic() - t)
        time.sleep(0.01)

    assert worst <= 0.2, f"事件循环最长阻塞 {worst * 1000:.0f}ms（上限 200ms）"


@pytest.mark.needs_ffmpeg
def test_indexing_runs_off_ui_thread(window, qtbot, fixture_path):
    """索引必须在 worker 线程 —— 章程 V.2。

    判据：open_file 立即返回（不等索引完成）。
    """
    t = time.monotonic()
    window.open_file(fixture_path("basic.mp4"))
    elapsed = time.monotonic() - t
    assert elapsed < 1.0, f"open_file 阻塞了 {elapsed:.2f}s，索引可能跑在 UI 线程"


@pytest.mark.needs_ffmpeg
def test_cancel_button_appears_during_work(window, qtbot, fixture_path):
    """忙碌时取消按钮出现，空闲时隐藏。

    用 isVisibleTo 而非 isVisible —— 后者对未 show() 的顶层窗口的子控件
    恒为 False，测不出「意图可见」。
    """
    window.open_file(fixture_path("basic.mp4"))
    assert window.btn_cancel.isVisibleTo(window) or not window.runner.busy
    qtbot.waitUntil(lambda: not window.runner.busy, timeout=20000)
    qtbot.waitUntil(
        lambda: not window.btn_cancel.isVisibleTo(window), timeout=3000
    )


@pytest.mark.needs_ffmpeg
def test_cancel_stops_indexing(window, qtbot, fixture_path):
    """FR-042：长任务可取消。"""
    window.open_file(fixture_path("basic.mp4"))
    window.runner.cancel_current()
    qtbot.waitUntil(lambda: not window.runner.busy, timeout=10000)
    # 取消后不应崩溃，状态栏有反馈
    assert window.lbl_mode.text()


# ------------------------------------------------- SC-011 无 FFmpeg 启动


def test_window_constructs_with_all_capabilities_missing(qtbot, monkeypatch):
    """SC-011：ffmpeg 不可用时窗口仍能构造，并提示受影响能力。"""
    monkeypatch.setenv("PATH", "")

    from video_analyzer.adapters.registry import probe
    from video_analyzer.gui.main_window import MainWindow

    registry = probe()
    assert registry.unavailable(), "测试前提不成立：应有不可用能力"

    w = MainWindow(registry=registry)
    qtbot.addWidget(w)

    # 必须提示，不能静默
    assert "不可用" in w.lbl_mode.text() or "⚠" in w.lbl_mode.text()
    assert w.lbl_mode.toolTip(), "缺少受影响能力的详细说明"


def test_window_constructs_with_no_registry(qtbot):
    """registry 为 None（未探测）也不应崩溃。"""
    from video_analyzer.gui.main_window import MainWindow

    w = MainWindow(registry=None)
    qtbot.addWidget(w)
    assert w.isEnabled()


def test_app_main_importable_without_display():
    """gui.app 可 import —— 保证 analyze.py 的错误处理路径可达。"""
    from video_analyzer.gui import app

    assert callable(app.main)
