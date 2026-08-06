"""逐块数据导出符合 block-info.v1.schema.json（T097）。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

pytestmark = pytest.mark.needs_ffmpeg


@pytest.fixture(scope="module")
def validator(contract_dir: Path) -> Draft202012Validator:
    schema = json.loads((contract_dir / "block-info.v1.schema.json").read_text())
    return Draft202012Validator(schema)


def _run_blocks(path: Path, *args: str) -> tuple[int, dict | None, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "video_analyzer.cli.main", "blocks", str(path),
         "--json", *args],
        capture_output=True, text=True, check=False,
    )
    data = None
    if proc.stdout.strip():
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            pass
    return proc.returncode, data, proc.stderr


@pytest.mark.parametrize("frame", [0, 1, 3, 30])
def test_blocks_export_passes_schema(frame, fixture_path, validator):
    code, data, err = _run_blocks(fixture_path("basic.mp4"), "--frame", str(frame))
    assert code == 0, err
    assert data is not None, f"stdout 不是合法 JSON：{err}"
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors[:5]]


def test_stdout_is_pure_json(fixture_path):
    """--json 时 stdout 只含 JSON，进度走 stderr（cli-contract.md）。"""
    code, data, _ = _run_blocks(fixture_path("basic.mp4"), "--frame", "1")
    assert code == 0
    assert data is not None


def test_multi_slice_frame_reports_slice_index(fixture_path, validator):
    code, data, err = _run_blocks(
        fixture_path("edge_multi_slice.h264"), "--frame", "3"
    )
    assert code == 0, err
    assert not list(validator.iter_errors(data))
    slices = {b["slice_index"] for b in data["blocks"]}
    assert len(slices) > 1, f"多 slice 帧应有多个切片索引，实际 {slices}"


def test_display_order_flag(fixture_path, validator):
    code, data, err = _run_blocks(
        fixture_path("basic.mp4"), "--frame", "2", "--display-order"
    )
    assert code == 0, err
    assert not list(validator.iter_errors(data))


def test_out_of_range_frame_returns_unavailable_not_error(fixture_path, validator):
    """越界帧号：返回 unavailable 且退出码 0，不是错误（章程 I.1）。"""
    code, data, _ = _run_blocks(fixture_path("basic.mp4"), "--frame", "9999")
    assert code == 0
    assert data is not None
    assert data["availability"] != "available"
    assert data["blocks"] == []
    assert data["unavailable_reason_zh"]
    assert not list(validator.iter_errors(data))


def test_qp_granularity_present_in_export(fixture_path):
    """QP 粒度必须出现在导出里 —— 消费者要能区分块级与切片级。"""
    _, data, _ = _run_blocks(fixture_path("basic.mp4"), "--frame", "1")
    assert data["blocks"]
    assert data["blocks"][0]["qp_granularity"] == "block"


def test_mv_units_documented_in_export(fixture_path):
    """MV 以 1/4 像素整数导出 —— 与 schema 描述一致。"""
    _, data, _ = _run_blocks(fixture_path("basic.mp4"), "--frame", "3")
    mvs = [mv for b in data["blocks"] for mv in b["motion_vectors"]]
    assert mvs
    assert all(isinstance(mv["mv_x"], int) for mv in mvs)
