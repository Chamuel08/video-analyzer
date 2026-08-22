"""播放条与播放循环（v0.7）。

计时逻辑本身在 `tests/unit/test_playback.py`；本文件测的是
「接到 Qt 与主窗口之后还对不对」。
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

pytestmark = [pytest.mark.needs_gui, pytest.mark.needs_ffmpeg]


def _pump(qtbot, seconds: float) -> None:
    """推进事件循环若干秒。

    ⚠️ **必须用 `qtbot.wait` 而非手写 `processEvents()` 循环。**
    后者会在 pytest-qt 的管理之外派发 worker 信号，留下的状态让
    后续文件里的测试段错误（实测 `test_smoke::test_goto_frame_updates`
    崩，exit 139，且只在本文件先跑的顺序下出现）。
    只有调用 `_pump` 的那几个测试会触发 —— 即真正播放起来的那些。
    """
    qtbot.wait(int(seconds * 1000))


@pytest.fixture
def window(qtbot, fixture_path):
    """⚠️ **必须用 `qtbot.addWidget`** 而非裸 `MainWindow`。

    裸建的窗口不受 pytest-qt 管理，测试结束后仍留在 Qt 的对象树里；
    后续文件里的测试再建窗口时会崩（实测 `test_smoke` 的
    `test_goto_frame_updates` 段错误，exit 139，且只在
    「本文件先跑」的顺序下出现）。
    """
    from video_analyzer.gui.main_window import MainWindow

    w = MainWindow()
    qtbot.addWidget(w)
    w.show()
    w.open_file(Path(fixture_path("basic.h264")))
    qtbot.waitUntil(
        lambda: w.session is not None and w.session.index is not None,
        timeout=20000,
    )
    yield w
    # **只停播放器与 worker，不 close()** —— 与本目录其余 GUI 测试
    # 一致（它们都不关窗，靠 qtbot 统一回收）。
    # 自己 close() 会让窗口在后续测试的嵌套事件循环里被删除，
    # 触发 Qt 的 mainThreadDeletionHandler 而段错误。
    w.playback.stop()
    w.runner.cancel_current()
    w.runner.wait(3000)


def test_slider_range_matches_frame_count(window):
    assert window.seek.maximum() == window.session.frame_count - 1


def test_position_label_shows_frame_and_total(window):
    text = window.lbl_position.text()
    assert f"/ {window.session.frame_count} 帧" in text
    assert "25fps" in text


def test_play_advances_and_pause_holds(qtbot, window):
    """播放推进、暂停**原地定住** —— 这是本功能的核心诉求。"""
    window.playback.play()
    assert window.playback.state.playing
    _pump(qtbot, 1.5)

    advanced = window.state.current_frame
    assert advanced > 0, "播放未推进"

    window.playback.pause()
    assert not window.playback.state.playing
    held = window.state.current_frame
    _pump(qtbot, 0.6)
    assert window.state.current_frame == held, "暂停后仍在走帧"


def test_play_button_text_reflects_state(qtbot, window):
    assert window.btn_play.text() == "▶"
    window.playback.play()
    assert window.btn_play.text() == "⏸"
    window.playback.pause()
    assert window.btn_play.text() == "▶"


def test_manual_step_pauses_playback(qtbot, window):
    """手动步进即接管 —— 否则按方向键像没反应。"""
    window.playback.play()
    _pump(qtbot, 0.3)
    window.step_frame(1)
    assert not window.playback.state.playing


def test_slider_follows_current_frame(qtbot, window):
    window.goto_frame(7)
    _pump(qtbot, 0.4)
    assert window.seek.value() == 7


def test_seek_jumps_to_frame(qtbot, window):
    window.seek.setValue(12)
    _pump(qtbot, 0.6)
    assert window.state.current_frame == 12


def test_stops_at_end_without_loop(qtbot, window):
    """播到末尾自动停 —— 不循环时不该越界。"""
    total = window.session.frame_count
    window.goto_frame(total - 2)
    _pump(qtbot, 0.3)
    window.playback.state.loop = False
    window.playback.play()
    _pump(qtbot, 1.5)
    assert not window.playback.state.playing
    assert window.state.current_frame == total - 1


def test_loop_wraps_to_start(qtbot, window):
    total = window.session.frame_count
    window.goto_frame(total - 2)
    _pump(qtbot, 0.3)
    window.playback.state.loop = True
    window.playback.play()
    _pump(qtbot, 1.5)
    window.playback.pause()
    # 绕回开头后又往前走了几帧，故只断言「不在末尾」
    assert window.state.current_frame < total - 1


def test_reports_actual_fps_when_behind(qtbot, window):
    """跟不上时如实报实测帧率，不假装流畅（章程 I.1）。

    ⚠️ 标签必须在**暂停前**读 —— `pause()` 会 `reset_timing()`
    清掉样本，之后 `actual_fps` 就是 None、标签也不再带「实测」。
    这不是缺陷：暂停后没有「当前帧率」可言。
    """
    window.playback.play()
    _pump(qtbot, 2.0)
    st = window.playback.state
    actual = st.actual_fps
    text_while_playing = window.lbl_position.text()
    window.playback.pause()

    assert actual is not None, "播放 2 秒后仍测不出帧率"
    if actual < st.fps * 0.8:
        assert "实测" in text_while_playing, (
            f"实测 {actual:.1f}fps 低于目标 {st.fps}fps，标签却未标注："
            f"{text_while_playing}"
        )
