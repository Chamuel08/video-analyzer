"""CLI 契约（T116）。

依据 contracts/cli-contract.md 的四条测试要求：
1. 每个命令的 --json 输出通过对应 schema 校验
2. 每个退出码至少一个触发场景
3. --json 模式下 stdout 为合法 JSON（无进度污染）
4. FFmpeg 不可用时 va tools 仍成功（SC-011）
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CLI = [sys.executable, "-m", "video_analyzer.cli.main"]

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INPUT_MISSING = 2
EXIT_UNSUPPORTED = 3
EXIT_ISSUES = 4
EXIT_TOOL_MISSING = 5


def run(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        CLI + list(args), capture_output=True, text=True, check=False,
        env={**os.environ, **(env or {})},
    )


# --------------------------------------------- 3. --json 输出纯净


@pytest.mark.needs_ffmpeg
@pytest.mark.parametrize(
    "cmd,extra",
    [
        ("doctor", []),
        ("probe", []),
        ("tools", []),
        ("frames", []),
        ("blocks", ["--frame", "1"]),
    ],
)
def test_json_stdout_is_pure_json(cmd, extra, fixture_path):
    """--json 时 stdout 只含 JSON，进度与日志走 stderr。"""
    args = [cmd, "--json"]
    if cmd != "doctor":
        args = [cmd, str(fixture_path("basic.mp4")), "--json"]
    proc = run(*args, *extra)
    assert proc.returncode == EXIT_OK, proc.stderr
    json.loads(proc.stdout)  # 抛异常即失败


@pytest.mark.needs_ffmpeg
def test_analyze_json_output(tmp_path, fixture_path):
    proc = run(
        "analyze", str(fixture_path("basic.mp4")),
        "--out", str(tmp_path), "--no-blocks", "--json",
    )
    assert proc.returncode == EXIT_OK, proc.stderr
    data = json.loads(proc.stdout)
    assert "files" in data
    assert data["frame_count"] == 60


# ------------------------------------------------- 1. schema 校验


@pytest.mark.needs_ffmpeg
def test_tools_json_passes_schema(fixture_path, contract_dir):
    from jsonschema import Draft202012Validator

    schema = json.loads((contract_dir / "coding-tools.v1.schema.json").read_text())
    proc = run("tools", str(fixture_path("basic.mp4")), "--json")
    data = json.loads(proc.stdout)
    assert not list(Draft202012Validator(schema).iter_errors(data))


@pytest.mark.needs_ffmpeg
def test_blocks_json_passes_schema(fixture_path, contract_dir):
    from jsonschema import Draft202012Validator

    schema = json.loads((contract_dir / "block-info.v1.schema.json").read_text())
    proc = run("blocks", str(fixture_path("basic.mp4")), "--frame", "3", "--json")
    data = json.loads(proc.stdout)
    assert not list(Draft202012Validator(schema).iter_errors(data))


@pytest.mark.needs_ffmpeg
def test_analyze_writes_schema_valid_files(tmp_path, fixture_path, contract_dir):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    proc = run(
        "analyze", str(fixture_path("basic.mp4")),
        "--out", str(tmp_path), "--frames", "0-4",
    )
    assert proc.returncode == EXIT_OK, proc.stderr

    report = tmp_path / "basic_analysis.json"
    csv = tmp_path / "basic_stats.csv"
    assert report.exists() and csv.exists()

    names = (
        "stream-analysis.v1.schema.json",
        "coding-tools.v1.schema.json",
        "block-info.v1.schema.json",
    )
    schemas = {n: json.loads((contract_dir / n).read_text()) for n in names}
    registry = Registry().with_resources(
        [(n, Resource.from_contents(s)) for n, s in schemas.items()]
    )
    validator = Draft202012Validator(schemas[names[0]], registry=registry)
    assert not list(validator.iter_errors(json.loads(report.read_text())))


# ------------------------------------------------- 2. 退出码覆盖


def test_exit_ok():
    assert run("doctor").returncode == EXIT_OK


def test_exit_usage_missing_required_arg(fixture_path):
    """缺 --out → 1。"""
    assert run("analyze", str(fixture_path("basic.mp4"))).returncode == EXIT_USAGE


def test_exit_usage_bad_frame_spec(tmp_path, fixture_path):
    proc = run(
        "analyze", str(fixture_path("basic.mp4")),
        "--out", str(tmp_path), "--frames", "abc",
    )
    assert proc.returncode == EXIT_USAGE


def test_exit_input_missing():
    """文件不存在 → 2。"""
    assert run("probe", "/nonexistent/file.mp4").returncode == EXIT_INPUT_MISSING


def test_exit_unsupported_format(tmp_path):
    """非视频输入 → 3。"""
    bad = tmp_path / "notvideo.txt"
    bad.write_text("hello")
    assert run("probe", str(bad)).returncode == EXIT_UNSUPPORTED


@pytest.mark.needs_ffmpeg
def test_exit_issues_with_fail_on(tmp_path, fixture_path):
    """坏流 + --fail-on error → 4。"""
    proc = run(
        "analyze", str(fixture_path("corrupt_no_sps.h264")),
        "--out", str(tmp_path), "--no-blocks", "--fail-on", "error",
    )
    assert proc.returncode == EXIT_ISSUES


@pytest.mark.needs_ffmpeg
def test_fail_on_not_triggered_by_clean_stream(tmp_path, fixture_path):
    proc = run(
        "analyze", str(fixture_path("basic.mp4")),
        "--out", str(tmp_path), "--no-blocks", "--fail-on", "error",
    )
    assert proc.returncode == EXIT_OK


def test_exit_tool_missing_with_strict():
    """doctor --strict 在能力缺失时 → 5。"""
    proc = run("doctor", "--strict", env={"PATH": "/usr/bin:/bin"})
    assert proc.returncode == EXIT_TOOL_MISSING


# ------------------------------------------- 4. 无 FFmpeg 时的行为


def test_doctor_succeeds_without_ffmpeg():
    """SC-011：doctor 无 ffmpeg 时仍返回 0（报告而非判定失败）。"""
    proc = run("doctor", env={"PATH": "/usr/bin:/bin"})
    assert proc.returncode == EXIT_OK
    assert "语法层" in proc.stdout


def test_doctor_reports_missing_capabilities():
    proc = run("doctor", "--json", env={"PATH": "/usr/bin:/bin"})
    data = json.loads(proc.stdout)
    assert data["capabilities"]["syntax"]["availability"] == "available"
    assert data["capabilities"]["decode"]["availability"] != "available"


# ------------------------------------------------------------ 其它


@pytest.mark.needs_ffmpeg
def test_frames_type_filter(fixture_path):
    proc = run("frames", str(fixture_path("basic.mp4")), "--type", "I", "--json")
    data = json.loads(proc.stdout)
    assert len(data) == 4
    assert all(e["frame_type"] == "I" for e in data)


@pytest.mark.needs_ffmpeg
def test_frames_limit(fixture_path):
    proc = run("frames", str(fixture_path("basic.mp4")), "--limit", "5", "--json")
    assert len(json.loads(proc.stdout)) == 5


@pytest.mark.needs_ffmpeg
def test_extract_produces_annexb(tmp_path, fixture_path):
    out = tmp_path / "out.h264"
    proc = run("extract", str(fixture_path("basic.mp4")), "--out", str(out))
    assert proc.returncode == EXIT_OK
    head = out.read_bytes()[:4]
    assert head.startswith(b"\x00\x00\x01") or head == b"\x00\x00\x00\x01"


@pytest.mark.needs_ffmpeg
def test_blocks_unavailable_frame_still_exits_zero(fixture_path):
    """数据不可用不是错误 → 退出码 0（章程 I.1）。"""
    proc = run(
        "blocks", str(fixture_path("basic.mp4")), "--frame", "99999", "--json"
    )
    assert proc.returncode == EXIT_OK
    data = json.loads(proc.stdout)
    assert data["availability"] != "available"
    assert data["blocks"] == []


def test_help_lists_all_subcommands():
    proc = run("--help")
    for cmd in ("doctor", "probe", "extract", "analyze", "tools", "frames", "blocks"):
        assert cmd in proc.stdout
