"""FFmpeg 子进程封装。

**这是本仓库唯一允许调用 ffmpeg/ffprobe 的地方之一**（章程 IV.1，
由 tests/integration/test_import_boundaries.py 断言）。

注意本模块刻意**不与 ffmpeg 语义耦合**：它只管「跑一个命令、拿结构化结果、
支持取消与超时」。命令行的构造在 probe.py / decode.py / blockdata.py 里。
这使 v0.3 的 libaom adapter 与 v0.4 的 VTM adapter 可以直接复用它
（见 specs/003 与 specs/004 的 plan）。
"""

from __future__ import annotations

import json
import subprocess
import threading
from dataclasses import dataclass
from typing import Sequence

DEFAULT_TIMEOUT = 120.0


class ExternalToolError(RuntimeError):
    """外部工具执行失败。携带足够的诊断信息以便上报为 AnalysisIssue。"""

    def __init__(
        self,
        message_zh: str,
        *,
        argv: Sequence[str],
        returncode: int | None = None,
        stderr: str = "",
    ) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh
        self.argv = list(argv)
        self.returncode = returncode
        self.stderr = stderr

    def __str__(self) -> str:  # pragma: no cover - 诊断用
        tail = self.stderr.strip().splitlines()[-3:]
        suffix = ("\n  " + "\n  ".join(tail)) if tail else ""
        return f"{self.message_zh}（退出码 {self.returncode}）{suffix}"


class CancelToken:
    """协作式取消令牌。

    UI 侧在用户点「取消」时调用 cancel()；runner 在轮询点检查并终止子进程。
    用线程事件而非信号，因为解析工作跑在 QThreadPool 的 worker 线程里
    （章程 V.2），信号只能在主线程处理。
    """

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise Cancelled()


class Cancelled(Exception):
    """操作被用户取消。不是错误，调用方应静默收尾。"""


@dataclass(frozen=True)
class RunResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str


def run(
    argv: Sequence[str],
    *,
    timeout: float | None = DEFAULT_TIMEOUT,
    cancel: CancelToken | None = None,
    check: bool = True,
    poll_interval: float = 0.1,
) -> RunResult:
    """执行命令并返回结果。

    :param check: True 时非零退出码抛 ExternalToolError
    :raises Cancelled: cancel 令牌被触发
    :raises ExternalToolError: 启动失败、超时，或 check=True 时非零退出
    """
    argv = [str(a) for a in argv]
    if cancel is not None:
        cancel.raise_if_cancelled()

    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError as exc:
        raise ExternalToolError(
            f"无法启动 {argv[0]}：{exc}", argv=argv
        ) from exc

    stdout, stderr = _communicate(proc, argv, timeout=timeout, cancel=cancel, poll=poll_interval)

    result = RunResult(argv=argv, returncode=proc.returncode, stdout=stdout, stderr=stderr)
    if check and proc.returncode != 0:
        raise ExternalToolError(
            f"{argv[0]} 执行失败",
            argv=argv,
            returncode=proc.returncode,
            stderr=stderr,
        )
    return result


def _communicate(
    proc: subprocess.Popen[str],
    argv: Sequence[str],
    *,
    timeout: float | None,
    cancel: CancelToken | None,
    poll: float,
) -> tuple[str, str]:
    """等待子进程，期间响应取消。"""
    if cancel is None:
        try:
            return proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(proc)
            raise ExternalToolError(
                f"{argv[0]} 超时（{timeout}s）", argv=argv, returncode=proc.returncode
            ) from None

    # 有取消令牌时分片等待，使取消延迟不超过 poll 间隔（SC-010 的 200ms 预算）
    elapsed = 0.0
    while True:
        try:
            return proc.communicate(timeout=poll)
        except subprocess.TimeoutExpired:
            elapsed += poll
            if cancel.cancelled:
                _kill(proc)
                raise Cancelled() from None
            if timeout is not None and elapsed >= timeout:
                _kill(proc)
                raise ExternalToolError(
                    f"{argv[0]} 超时（{timeout}s）", argv=argv, returncode=proc.returncode
                ) from None


def _kill(proc: subprocess.Popen[str]) -> None:
    proc.kill()
    try:
        proc.communicate(timeout=5)
    except Exception:  # pragma: no cover - 兜底
        pass


def run_json(
    argv: Sequence[str],
    *,
    timeout: float | None = DEFAULT_TIMEOUT,
    cancel: CancelToken | None = None,
) -> dict:
    """执行并把 stdout 当 JSON 解析。

    章程 IV.4 要求主数据通路走结构化输出而非 stderr 文本，
    故 ffprobe 一律用 ``-of json`` 并经此函数。
    """
    result = run(argv, timeout=timeout, cancel=cancel, check=True)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ExternalToolError(
            f"{argv[0]} 输出不是合法 JSON：{exc}",
            argv=argv,
            returncode=result.returncode,
            stderr=result.stderr,
        ) from exc
