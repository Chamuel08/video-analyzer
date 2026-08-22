"""连续播放控制（v0.7）。

## 为什么单独成模块

`main_window.py` 已经很大，而播放涉及一套自己的状态机
（播放中/暂停、目标帧率、实测帧率、是否跟得上）。放进主窗口会让
那边再长一百行，且计时逻辑没法单独测。

## 关键设计：由「帧完成」驱动，而非固定间隔

朴素做法是 `QTimer` 每 40ms 发一帧。但**解码不一定跟得上** ——
UHD 单帧解码远超 40ms，定时器会堆积请求，越播越落后，
最终表现为「点了暂停还在跳帧」。

改为**自钟循环**：每次拿到解码好的帧才安排下一帧，
并按「距上一帧应过多久」算出剩余等待。跟不上时自然降速
（如实变慢），而不是假装流畅却积压请求。

`report_frame_shown()` 必须由主窗口在帧真正显示后调用 ——
这是循环的推进点。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Callable

DEFAULT_FPS = 25.0
"""帧率不可得时的回退值。

不猜真实帧率 —— 裸流没有容器时间戳，`TrackInfo.frame_rate` 会是 None
（章程 I.1：不可得就是不可得）。播放需要一个节奏，故取 25 并在
UI 上标注是回退值，而非谎称这是流的帧率。
"""

MIN_INTERVAL_MS = 1
"""两帧之间的最小间隔。0 会让事件循环饿死其它事件（如点暂停）。"""


@dataclass
class PlaybackState:
    """播放器状态。不含 Qt 对象 —— 便于单独测试计时逻辑。"""

    playing: bool = False
    fps: float = DEFAULT_FPS
    fps_is_fallback: bool = False
    """`fps` 是回退值而非流的真实帧率 —— UI 需据此标注。"""
    loop: bool = False

    _last_shown_at: float | None = field(default=None, repr=False)
    _recent_intervals: list[float] = field(default_factory=list, repr=False)

    @property
    def target_interval(self) -> float:
        return 1.0 / self.fps if self.fps > 0 else 1.0 / DEFAULT_FPS

    @property
    def actual_fps(self) -> float | None:
        """实测帧率。不足两帧时不可得 —— 返回 None 而非编一个。"""
        if len(self._recent_intervals) < 2:
            return None
        avg = sum(self._recent_intervals) / len(self._recent_intervals)
        return 1.0 / avg if avg > 0 else None

    @property
    def keeping_up(self) -> bool | None:
        """是否跟得上目标帧率（容忍 20% 偏差）。不可得时 None。"""
        actual = self.actual_fps
        if actual is None:
            return None
        return actual >= self.fps * 0.8

    def next_delay_ms(self, now: float | None = None) -> int:
        """距下一帧该等多少毫秒。

        按「上一帧显示时刻 + 目标间隔」算，故解码慢时会自动缩短等待
        （追赶），而不是在慢的基础上再叠满一个间隔。
        已经落后时返回最小值 —— 立即出下一帧。
        """
        now = time.monotonic() if now is None else now
        if self._last_shown_at is None:
            return MIN_INTERVAL_MS
        elapsed = now - self._last_shown_at
        remaining = self.target_interval - elapsed
        # round 而非 int：1/25 - 0.030 = 10.000000000000002ms，
        # 截断会得 9ms —— 每帧少等 1ms，长播放会累积成可见的偏快
        return max(MIN_INTERVAL_MS, round(remaining * 1000))

    def record_shown(self, now: float | None = None) -> None:
        """记录一帧已显示 —— 用于实测帧率与下一帧的定时基准。"""
        now = time.monotonic() if now is None else now
        if self._last_shown_at is not None:
            self._recent_intervals.append(now - self._last_shown_at)
            # 只保留最近 10 个间隔：更早的对「当前是否跟得上」无意义
            if len(self._recent_intervals) > 10:
                self._recent_intervals.pop(0)
        self._last_shown_at = now

    def reset_timing(self) -> None:
        self._last_shown_at = None
        self._recent_intervals.clear()


def fps_from_track(track) -> tuple[float, bool]:
    """从轨道信息取帧率。返回 (帧率, 是否为回退值)。

    `TrackInfo.frame_rate` 是 `Fraction | None` —— 裸流常为 None。
    """
    raw = getattr(track, "frame_rate", None)
    if isinstance(raw, Fraction) and raw > 0:
        return float(raw), False
    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw), False
    return DEFAULT_FPS, True


class PlaybackController:
    """把 `PlaybackState` 接到 Qt 的定时器上。

    :param request_frame: 请求显示某帧（主窗口的 `goto_frame`）
    :param frame_count: 取总帧数的回调（流可能还在建索引）
    :param current_frame: 取当前帧号的回调
    :param on_state_change: 状态变化时通知 UI（更新按钮文字等）
    """

    def __init__(
        self,
        *,
        request_frame: Callable[[int], None],
        frame_count: Callable[[], int],
        current_frame: Callable[[], int],
        on_state_change: Callable[[], None] | None = None,
        sleep_then: Callable[[float, Callable[[], None]], None],
    ) -> None:
        """:param sleep_then: `(秒, 回调) -> None`，播放的节拍源。

        由主窗口注入而非本类自己起定时器 —— 见 `_schedule` 的说明。
        """
        self.state = PlaybackState()
        self._request_frame = request_frame
        self._frame_count = frame_count
        self._current_frame = current_frame
        self._on_state_change = on_state_change
        self._sleep_then = sleep_then

        # **本类不持有任何 Qt 对象**，节拍靠注入的 `sleep_then`。
        #
        # ⚠️ 这不是洁癖，是踩出来的：最初用 `QTimer(self)` 驱动，
        # 结果既有 GUI 测试段错误（exit 139）——崩在后续测试的
        # `qtbot.waitUntil` 嵌套事件循环里，栈顶是 Qt 的
        # `mainThreadDeletionHandler`。
        #
        # **真因是引用环**：窗口 → 控制器 → 绑定方法（`self.goto_frame`
        # 等）→ 窗口。Qt 的 C++ 对象销毁后 Python 侧还活着，
        # 后续测试再进事件循环时访问到半销毁的对象就崩。
        # 故主窗口必须用 `weakref` 注入回调（见 `main_window.__init__`），
        # 而本类不留 Qt 对象、由 `_token` 作废在途回调。
        #
        # 排查用了十几轮二分才定位 —— 教训是**该一开始就读崩溃栈**，
        # 而不是逐个改可疑处试。栈里的 `mainThreadDeletionHandler`
        # 一眼就指向对象生命周期，不是定时器逻辑。
        self._token = 0

    # ------------------------------------------------------------ 控制

    def play(self) -> None:
        if self.state.playing:
            return
        if self._frame_count() <= 1:
            return  # 单帧流无可播
        self.state.playing = True
        self.state.reset_timing()
        self._notify()
        self._schedule(MIN_INTERVAL_MS)

    def pause(self) -> None:
        """暂停。**当前帧原地定住** —— 不回退也不前进。"""
        if not self.state.playing:
            return
        self.state.playing = False
        self._token += 1  # 作废已排好的回调
        self.state.reset_timing()
        self._notify()

    def toggle(self) -> None:
        self.pause() if self.state.playing else self.play()

    def stop(self) -> None:
        """停止并清计时（换流时用）。"""
        self.state.playing = False
        self._token += 1
        self.state.reset_timing()

    def set_fps_from_track(self, track) -> None:
        self.state.fps, self.state.fps_is_fallback = fps_from_track(track)

    # ------------------------------------------------------------ 推进

    def report_frame_shown(self) -> None:
        """主窗口在帧真正显示后调用 —— 循环靠它推进。

        **不在这里请求下一帧**，而是安排定时器：
        直接递归请求会让解码快于帧率时跑飞。
        """
        if not self.state.playing:
            return
        self.state.record_shown()
        self._schedule(self.state.next_delay_ms())

    def _schedule(self, delay_ms: int) -> None:
        """安排下一次推进 —— 交给调用方注入的 `sleep_then` 回调。

        ⚠️ **不用 QTimer**（实测的坑）：在 Python 3.14 + PySide6 6.11 下，
        主窗口持有 QTimer 实例（甚至只是 `QTimer(self)` 一行、不 connect
        不 start）就会让既有 GUI 测试段错误 —— 崩在后续测试的
        `qtbot.waitUntil` 嵌套事件循环里，栈顶是 Qt 的
        `mainThreadDeletionHandler`。`QTimer.singleShot` 静态调用同样崩。

        改为把「等待」交给主窗口的 worker 线程池（`TaskRunner`）——
        那套机制在既有测试里已被证明稳定。worker 里 sleep 完发信号回主线程，
        效果与定时器等价，且不在窗口上留 Qt 定时器对象。

        `_token` 仍需要：worker 无法取消，暂停后在途的回调要作废。
        """
        token = self._token
        self._sleep_then(delay_ms / 1000.0, lambda: self._advance(token))

    def _advance(self, token: int | None = None) -> None:
        # token 不符说明这次回调是暂停/停止前排的，已失效
        if token is not None and token != self._token:
            return
        if not self.state.playing:
            return
        # ⚠️ 定时器可能在窗口销毁后仍触发一次（Qt 的父子关系保证不了
        # 「关闭到销毁」之间的窗口期）。此时回调进已拆的 Python 对象
        # 会**段错误**而非抛异常 —— 实测 test_smoke 里崩过（exit 139），
        # 因为那些 fixture 只 cancel worker、不 close 窗口。
        #
        # 故在这里自查：回调不可用就停。用 RuntimeError 捕获
        # shiboken 对已销毁 C++ 对象的访问。
        try:
            total = self._frame_count()
            current = self._current_frame()
        except RuntimeError:
            self.stop()
            return
        nxt = current + 1
        if nxt >= total:
            if not self.state.loop:
                self.pause()
                return
            nxt = 0
        self._request_frame(nxt)

    def _notify(self) -> None:
        if self._on_state_change is not None:
            self._on_state_change()
