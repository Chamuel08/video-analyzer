"""TaskRunner 的忙闲判定与取消。

这组测试守的是一个曾导致**全套测试无限挂起**的竞态：
`busy` 原先读 `QThreadPool.activeThreadCount()`，它不计入已排队未启动的
任务。本仓库存在链式提交（解码完成 → 预取逐块），于是出现假空档 ——
等 `not busy` 的一方要么误判全部完成，要么永远等不到真空档。
"""

from __future__ import annotations

import threading

import pytest

pytest.importorskip("PySide6")
pytestmark = pytest.mark.needs_gui

from video_analyzer.gui.workers import (  # noqa: E402
    IterWorker,
    TaskRunner,
    Worker,
)


def _wait_idle(qtbot, runner: TaskRunner, timeout: int = 5000) -> None:
    qtbot.waitUntil(lambda: not runner.busy, timeout=timeout)


def test_busy_false_before_any_submit(qtbot):
    assert not TaskRunner().busy


def test_busy_true_until_result_is_consumed(qtbot):
    """busy 必须覆盖到主线程处理完结果为止。

    若只覆盖到 worker 线程算完，链式提交的下一个任务尚未登记时
    会有一瞬 busy 为假 —— 那正是挂起的根源。
    """
    runner = TaskRunner()
    release = threading.Event()
    seen_busy_in_slot: list[bool] = []

    worker = Worker(lambda cancel=None: release.wait(5) or "done")
    worker.signals.finished.connect(
        lambda _r: seen_busy_in_slot.append(runner.busy)
    )
    runner.submit(worker)
    assert runner.busy, "提交后应立即为忙"

    release.set()
    _wait_idle(qtbot, runner)

    assert seen_busy_in_slot == [True], (
        "业务槽执行时 busy 应仍为真 —— 否则链式提交会撞上假空档"
    )


def test_chained_submit_never_reports_false_idle(qtbot):
    """链式提交：第一个任务的槽里再提交，busy 不得出现空档。

    这直接复刻 main_window 的 _on_frame_decoded → _prefetch_blocks。
    """
    runner = TaskRunner()
    second_done = threading.Event()

    def _chain(_result):
        nxt = Worker(lambda cancel=None: "second")
        nxt.signals.finished.connect(lambda _r: second_done.set())
        runner.submit(nxt)

    first = Worker(lambda cancel=None: "first")
    first.signals.finished.connect(_chain)
    runner.submit(first)

    qtbot.waitUntil(lambda: second_done.is_set(), timeout=5000)
    _wait_idle(qtbot, runner)
    assert not runner.busy


def test_busy_clears_after_failure(qtbot):
    """失败路径也要销账，否则 busy 恒真。"""
    runner = TaskRunner()
    failures: list[str] = []

    def _boom(cancel=None):
        raise ValueError("炸了")

    worker = Worker(_boom)
    worker.signals.failed.connect(failures.append)
    runner.submit(worker)

    _wait_idle(qtbot, runner)
    assert failures, "失败应发 failed 信号"


def test_busy_clears_after_cancel(qtbot):
    """取消路径也要销账。"""
    from video_analyzer.adapters.ffmpeg.runner import Cancelled

    runner = TaskRunner()
    cancelled: list[bool] = []

    def _cancellable(cancel=None):
        raise Cancelled()

    worker = Worker(_cancellable)
    worker.signals.cancelled.connect(lambda: cancelled.append(True))
    runner.submit(worker)

    _wait_idle(qtbot, runner)
    assert cancelled


def test_cancel_current_reaches_every_pending_worker(qtbot):
    """池有多个线程时，取消必须覆盖全部在跑的任务。

    原实现只保留最后一个 worker 引用，前一个取消不到。
    """
    runner = TaskRunner(max_threads=2)
    started = threading.Barrier(3, timeout=5)
    cancelled_flags: list[bool] = []

    def _long(cancel=None):
        started.wait()
        for _ in range(200):
            if cancel is not None and cancel.cancelled:
                cancelled_flags.append(True)
                return "cancelled"
            threading.Event().wait(0.01)
        return "finished"

    workers = [Worker(_long) for _ in range(2)]
    for w in workers:
        runner.submit(w)

    started.wait()  # 两个 worker 都已进入循环
    runner.cancel_current()
    _wait_idle(qtbot, runner)

    assert len(cancelled_flags) == 2, (
        f"两个 worker 都应被取消，实际 {len(cancelled_flags)} 个"
    )


def test_iter_worker_reports_progress_then_clears_busy(qtbot):
    runner = TaskRunner()
    progress: list[int] = []

    def _gen(cancel=None):
        yield from range(3)

    worker = IterWorker(_gen, result_getter=lambda: "final")
    worker.signals.progress.connect(progress.append)
    runner.submit(worker)

    _wait_idle(qtbot, runner)
    assert progress == [0, 1, 2]


def test_clear_drops_accounting(qtbot):
    """窗口关闭后信号无人接收，clear 负责清账。"""
    runner = TaskRunner()
    release = threading.Event()
    worker = Worker(lambda cancel=None: release.wait(5))
    runner.submit(worker)
    assert runner.busy

    runner.clear()
    assert not runner.busy, "clear 后不应残留记账"
    release.set()
    runner.wait(3000)
