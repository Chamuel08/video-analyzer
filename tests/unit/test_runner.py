"""子进程封装：取消、超时、错误上报。

取消延迟直接关系 SC-010（UI 响应 ≤ 200ms），故 poll_interval 的行为要有测试。
"""

from __future__ import annotations

import time

import pytest

from video_analyzer.adapters.ffmpeg.runner import (
    Cancelled,
    CancelToken,
    ExternalToolError,
    run,
    run_json,
)


def test_run_captures_stdout():
    r = run(["echo", "hello"])
    assert r.returncode == 0
    assert r.stdout.strip() == "hello"


def test_nonzero_exit_raises_with_diagnostics():
    with pytest.raises(ExternalToolError) as ei:
        run(["sh", "-c", "echo boom >&2; exit 7"])
    err = ei.value
    assert err.returncode == 7
    assert "boom" in err.stderr
    assert err.argv[0] == "sh"


def test_check_false_returns_nonzero_without_raising():
    r = run(["sh", "-c", "exit 9"], check=False)
    assert r.returncode == 9


def test_missing_executable_raises_readable_error():
    with pytest.raises(ExternalToolError) as ei:
        run(["definitely_not_a_real_binary_xyz"])
    assert "无法启动" in ei.value.message_zh


def test_timeout_kills_process():
    start = time.monotonic()
    with pytest.raises(ExternalToolError) as ei:
        run(["sleep", "30"], timeout=0.5)
    assert time.monotonic() - start < 5
    assert "超时" in ei.value.message_zh


def test_cancel_before_start_raises_immediately():
    token = CancelToken()
    token.cancel()
    with pytest.raises(Cancelled):
        run(["echo", "never"], cancel=token)


def test_cancel_midway_terminates_promptly():
    """取消延迟须在 poll_interval 量级，不能等到进程自然结束。"""
    token = CancelToken()

    import threading

    threading.Timer(0.2, token.cancel).start()
    start = time.monotonic()
    with pytest.raises(Cancelled):
        run(["sleep", "30"], cancel=token, poll_interval=0.05)
    elapsed = time.monotonic() - start
    assert elapsed < 2.0, f"取消响应过慢：{elapsed:.2f}s"


def test_run_json_parses_stdout():
    data = run_json(["sh", "-c", 'echo \'{"a": 1}\''])
    assert data == {"a": 1}


def test_run_json_rejects_non_json():
    with pytest.raises(ExternalToolError) as ei:
        run_json(["echo", "not json at all"])
    assert "JSON" in ei.value.message_zh
