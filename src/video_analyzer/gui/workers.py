"""后台任务（T072、FR-042、章程 V.2）。

UI 线程不做重活：索引、解码、逐块提取都走 QThreadPool。
每个任务带 CancelToken，用户点取消能立即响应（SC-010 的 200ms 预算）。
"""

from __future__ import annotations

from typing import Any, Callable, Iterator

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from video_analyzer.adapters.ffmpeg.runner import CancelToken, Cancelled


class WorkerSignals(QObject):
    """QRunnable 不能直接发信号，故用独立的 QObject 承载。"""

    progress = Signal(object)
    """任意进度对象（如 IndexProgress）。"""
    finished = Signal(object)
    """任务结果。"""
    failed = Signal(str)
    """中文错误信息。"""
    cancelled = Signal()


class Worker(QRunnable):
    """执行一个函数，结果经信号回传。

    :param fn: 接受 ``cancel`` 关键字参数的可调用对象
    """

    def __init__(self, fn: Callable[..., Any], *args, **kwargs) -> None:
        super().__init__()
        self.signals = WorkerSignals()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self.cancel_token = CancelToken()

    @Slot()
    def run(self) -> None:
        try:
            result = self._fn(*self._args, cancel=self.cancel_token, **self._kwargs)
        except Cancelled:
            _emit(self.signals.cancelled)
        except Exception as exc:  # noqa: BLE001 — worker 异常必须变成信号
            _emit(self.signals.failed, _message_of(exc))
        else:
            _emit(self.signals.finished, result)

    def cancel(self) -> None:
        self.cancel_token.cancel()


class IterWorker(QRunnable):
    """执行一个生成器，逐项发 progress，结束后发 finished。

    用于索引这类需要进度回报的任务（FR-041）。
    """

    def __init__(
        self,
        fn: Callable[..., Iterator[Any]],
        *args,
        result_getter: Callable[[], Any] | None = None,
        **kwargs,
    ) -> None:
        super().__init__()
        self.signals = WorkerSignals()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self._result_getter = result_getter
        self.cancel_token = CancelToken()

    @Slot()
    def run(self) -> None:
        try:
            for item in self._fn(*self._args, cancel=self.cancel_token, **self._kwargs):
                _emit(self.signals.progress, item)
        except Cancelled:
            _emit(self.signals.cancelled)
        except Exception as exc:  # noqa: BLE001
            _emit(self.signals.failed, _message_of(exc))
        else:
            result = self._result_getter() if self._result_getter else None
            _emit(self.signals.finished, result)

    def cancel(self) -> None:
        self.cancel_token.cancel()


def _emit(signal, *args) -> None:
    """发信号，若接收方已析构则静默放弃。

    worker 在后台线程跑完时窗口可能已关闭，此时 signals 的 QObject
    已被 Qt 回收，emit 会抛 RuntimeError("Signal source has been deleted")。
    这不是错误 —— 结果没人要了而已。
    """
    try:
        signal.emit(*args)
    except RuntimeError:
        pass


def _message_of(exc: Exception) -> str:
    """取异常的中文信息（本仓库异常都有 message_zh）。"""
    msg = getattr(exc, "message_zh", None)
    if msg:
        return str(msg)
    return f"{type(exc).__name__}: {exc}"


class TaskRunner:
    """任务调度器。持有当前任务以便取消。"""

    def __init__(self, max_threads: int = 2) -> None:
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(max_threads)
        self._current: Worker | IterWorker | None = None

    def submit(self, worker: Worker | IterWorker) -> None:
        self._current = worker
        self._pool.start(worker)

    def cancel_current(self) -> None:
        if self._current is not None:
            self._current.cancel()

    @property
    def busy(self) -> bool:
        return self._pool.activeThreadCount() > 0

    def wait(self, timeout_ms: int = 5000) -> bool:
        return self._pool.waitForDone(timeout_ms)
