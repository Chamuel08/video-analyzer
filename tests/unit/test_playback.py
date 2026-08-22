"""播放计时逻辑（v0.7）。

只测 `PlaybackState` —— 它不含 Qt 对象，故计时可用假时钟精确验证。
`PlaybackController` 的定时器接线由 GUI 测试覆盖。
"""

from __future__ import annotations

from fractions import Fraction

from video_analyzer.gui.playback import (
    DEFAULT_FPS,
    MIN_INTERVAL_MS,
    PlaybackState,
    fps_from_track,
)


class _Track:
    def __init__(self, fr):
        self.frame_rate = fr


# ------------------------------------------------------- 帧率来源


def test_fps_from_fraction():
    fps, fallback = fps_from_track(_Track(Fraction(25, 1)))
    assert fps == 25.0 and fallback is False


def test_fps_from_ntsc_fraction():
    """29.97 用 30000/1001 表示 —— 不能截断成 30。"""
    fps, fallback = fps_from_track(_Track(Fraction(30000, 1001)))
    assert abs(fps - 29.97) < 0.01 and fallback is False


def test_fps_fallback_when_unavailable():
    """裸流没有容器时间戳，frame_rate 为 None —— 用回退值并标记。"""
    fps, fallback = fps_from_track(_Track(None))
    assert fps == DEFAULT_FPS and fallback is True


def test_fps_fallback_on_zero():
    """0 帧率是无效值，不能拿来算间隔（会除零）。"""
    fps, fallback = fps_from_track(_Track(Fraction(0, 1)))
    assert fps == DEFAULT_FPS and fallback is True


# ------------------------------------------------------- 定时


def test_first_frame_shows_immediately():
    s = PlaybackState(fps=25.0)
    assert s.next_delay_ms(now=100.0) == MIN_INTERVAL_MS


def test_delay_is_remaining_time_not_full_interval():
    """**解码慢时要追赶**：已过 30ms 就只等 10ms，而非再等满 40ms。

    若按「满间隔」算，慢解码会在慢的基础上再叠一个间隔，
    实际帧率变成目标的一半。
    """
    s = PlaybackState(fps=25.0)  # 目标间隔 40ms
    s.record_shown(now=100.0)
    assert s.next_delay_ms(now=100.030) == 10


def test_delay_floors_at_minimum_when_behind():
    """已落后时立即出下一帧，但不能返回 0（会饿死事件循环）。"""
    s = PlaybackState(fps=25.0)
    s.record_shown(now=100.0)
    assert s.next_delay_ms(now=100.500) == MIN_INTERVAL_MS


# ------------------------------------------------------- 实测帧率


def test_actual_fps_unavailable_with_too_few_samples():
    """不足两帧时如实返回 None，不编一个数（章程 I.1）。"""
    s = PlaybackState(fps=25.0)
    assert s.actual_fps is None
    s.record_shown(now=100.0)
    assert s.actual_fps is None


def test_actual_fps_measured():
    s = PlaybackState(fps=25.0)
    for i in range(4):
        s.record_shown(now=100.0 + i * 0.040)
    assert s.actual_fps is not None
    assert abs(s.actual_fps - 25.0) < 0.5


def test_keeping_up_detects_slow_decode():
    """实际 10fps 对目标 25fps —— 必须报「跟不上」而非静默。"""
    s = PlaybackState(fps=25.0)
    for i in range(4):
        s.record_shown(now=100.0 + i * 0.100)  # 100ms/帧 = 10fps
    assert s.keeping_up is False


def test_keeping_up_tolerates_small_jitter():
    s = PlaybackState(fps=25.0)
    for i in range(4):
        s.record_shown(now=100.0 + i * 0.042)  # 略慢，仍在 20% 容忍内
    assert s.keeping_up is True


def test_interval_window_is_bounded():
    """只保留最近 10 个间隔 —— 否则长播放里早期数据会拖住判断。"""
    s = PlaybackState(fps=25.0)
    for i in range(50):
        s.record_shown(now=100.0 + i * 0.040)
    assert len(s._recent_intervals) <= 10


def test_reset_clears_timing():
    s = PlaybackState(fps=25.0)
    for i in range(4):
        s.record_shown(now=100.0 + i * 0.040)
    s.reset_timing()
    assert s.actual_fps is None
    assert s.next_delay_ms(now=200.0) == MIN_INTERVAL_MS
