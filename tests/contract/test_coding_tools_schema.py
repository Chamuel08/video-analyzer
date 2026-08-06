"""工具清单导出符合 coding-tools.v1.schema.json（T057）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from video_analyzer.syntax.h264.parser import parse_stream
from video_analyzer.syntax.h264.tools import analyze_tools

FIXTURES = [
    "basic.h264",
    "tool_cavlc.h264",
    "tool_8x8dct_off.h264",
    "tool_direct_temporal.h264",
    "edge_multi_sps.h264",
]


@pytest.fixture(scope="module")
def validator(contract_dir: Path) -> Draft202012Validator:
    schema = json.loads((contract_dir / "coding-tools.v1.schema.json").read_text())
    return Draft202012Validator(schema)


@pytest.mark.parametrize("name", FIXTURES)
def test_tool_export_passes_schema(name, fixture_path, validator):
    result = parse_stream(fixture_path(name).read_bytes())
    payload = analyze_tools(result).to_contract_dict()
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    assert not errors, (
        f"{name} 导出未通过校验："
        f"{[f'{list(e.path)}: {e.message}' for e in errors[:5]]}"
    )


@pytest.mark.parametrize("name", FIXTURES)
def test_export_roundtrips_through_json(name, fixture_path):
    """导出物必须可 JSON 序列化（含中文、None 值）。"""
    result = parse_stream(fixture_path(name).read_bytes())
    payload = analyze_tools(result).to_contract_dict()
    text = json.dumps(payload, ensure_ascii=False)
    assert json.loads(text) == payload


def test_varies_export_includes_variations(fixture_path, validator):
    """state=varies 时 schema 要求 variations ≥ 2 项 —— 导出须满足。"""
    result = parse_stream(fixture_path("tool_direct_temporal.h264").read_bytes())
    payload = analyze_tools(result).to_contract_dict()
    varies = [t for t in payload["tools"] if t["state"] == "varies"]
    assert varies, "该 fixture 应产出 varies 工具项"
    for t in varies:
        assert len(t["variations"]) >= 2
    assert not list(validator.iter_errors(payload))


def test_every_tool_has_nonempty_evidence(fixture_path):
    """FR-015 在导出层的体现。"""
    result = parse_stream(fixture_path("basic.h264").read_bytes())
    payload = analyze_tools(result).to_contract_dict()
    for t in payload["tools"]:
        assert t["evidence"], f"{t['tool_id']} 无 evidence"


def test_null_element_value_is_allowed(fixture_path, validator):
    """字段缺失时 element_value 为 null —— schema 必须接受。"""
    result = parse_stream(fixture_path("tool_8x8dct_off.h264").read_bytes())
    payload = analyze_tools(result).to_contract_dict()
    t8 = next(t for t in payload["tools"] if t["tool_id"] == "transform_8x8")
    assert t8["evidence"][0]["element_value"] is None
    assert not list(validator.iter_errors(payload))
