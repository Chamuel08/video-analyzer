"""契约 schema 自身的合法性（T027）。

这些 schema 是跨层数据的权威定义（章程 VII.1）。它们自己若不合法，
后续所有契约测试都建立在流沙上，故单独校验。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

SCHEMA_NAMES = [
    "stream-analysis.v1.schema.json",
    "block-info.v1.schema.json",
    "coding-tools.v1.schema.json",
]


@pytest.fixture(scope="module")
def schemas(contract_dir: Path) -> dict[str, dict]:
    return {name: json.loads((contract_dir / name).read_text()) for name in SCHEMA_NAMES}


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_schema_is_valid_draft_2020_12(schemas: dict[str, dict], name: str):
    Draft202012Validator.check_schema(schemas[name])


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_schema_declares_expected_dialect(schemas: dict[str, dict], name: str):
    assert schemas[name]["$schema"] == "https://json-schema.org/draft/2020-12/schema"


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_internal_refs_resolve(schemas: dict[str, dict], name: str):
    """所有 #/$defs/... 引用必须指向存在的定义。

    拼错的 $ref 在校验时会静默通过（jsonschema 只在遇到该分支时报错），
    故显式扫一遍。
    """
    schema = schemas[name]
    defs = set(schema.get("$defs", {}))
    missing: list[str] = []

    def walk(node, path="$"):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                target = ref.split("/")[-1]
                if target not in defs:
                    missing.append(f"{path} -> {ref}")
            for k, v in node.items():
                walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")

    walk(schema)
    assert not missing, f"{name} 存在无法解析的 $ref：{missing}"


def test_cross_file_ref_resolves(contract_dir: Path, schemas: dict[str, dict]):
    """stream-analysis 引用 coding-tools —— 跨文件引用要能解析。"""
    main = schemas["stream-analysis.v1.schema.json"]
    # 用 referencing 库（RefResolver 已废弃）。按**相对文件名**注册，
    # 因为 stream-analysis 里写的是 $ref: "coding-tools.v1.schema.json"。
    registry = Registry().with_resources(
        [(name, Resource.from_contents(s)) for name, s in schemas.items()]
    )
    validator = Draft202012Validator(main, registry=registry)
    # 构造一个最小但结构完整的实例，确认跨文件引用被真正走到
    instance = _minimal_stream_analysis()
    errors = sorted(validator.iter_errors(instance), key=lambda e: e.path)
    assert not errors, f"最小实例未通过校验：{[e.message for e in errors][:3]}"


def _minimal_stream_analysis() -> dict:
    return {
        "schema_version": "1.0",
        "generated_at": "2026-08-03T12:00:00Z",
        "analyzer_version": "0.1.0.dev0",
        "media_source": {
            "path": "/tmp/a.h264",
            "container": "raw_annexb",
            "size_bytes": 100,
            "tracks": [{"index": 0, "codec": "h264", "is_supported": True}],
        },
        "elementary_stream": {
            "codec": "h264",
            "format": "annexb",
            "size_bytes": 100,
            "timestamps": {"availability": "unavailable_unsupported"},
        },
        "parameter_sets": [],
        "coding_tools": {"schema_version": "1.0", "codec": "h264", "tools": [
            {
                "tool_id": "entropy_coding",
                "name_zh": "熵编码模式",
                "name_std": "entropy_coding_mode_flag",
                "category": "entropy",
                "state": "enabled",
                "value_display": "CABAC",
                "evidence": [
                    {
                        "element_name": "entropy_coding_mode_flag",
                        "element_value": 1,
                        "structure": "pps",
                    }
                ],
                "source": "internal",
            }
        ]},
        "frame_index": [],
        "statistics": {"frame_count": 0, "gop_summary": {"gop_count": 0}},
        "issues": [],
        "capabilities": {
            "syntax": {"availability": "available"},
            "pixel": {"availability": "available"},
            "block": {"availability": "available"},
        },
    }


def test_block_info_requires_empty_blocks_when_unavailable(contract_dir: Path):
    """章程 I.1 在 schema 层的体现：不可用时 blocks 为空数组仍须合法。"""
    schema = json.loads((contract_dir / "block-info.v1.schema.json").read_text())
    validator = Draft202012Validator(schema)
    instance = {
        "schema_version": "1.0",
        "frame_number": 3,
        "availability": "unavailable_tool_missing",
        "unavailable_reason_zh": "未找到 ffmpeg",
        "blocks": [],
    }
    assert not list(validator.iter_errors(instance))


def test_coding_tools_rejects_varies_with_single_variation(contract_dir: Path):
    """state=varies 但只有一个 variation —— schema 必须拒绝。"""
    schema = json.loads((contract_dir / "coding-tools.v1.schema.json").read_text())
    validator = Draft202012Validator(schema)
    instance = {
        "schema_version": "1.0",
        "codec": "h264",
        "tools": [
            {
                "tool_id": "deblocking",
                "name_zh": "去块滤波",
                "name_std": "disable_deblocking_filter_idc",
                "category": "filter",
                "state": "varies",
                "value_display": "变化",
                "evidence": [
                    {
                        "element_name": "disable_deblocking_filter_idc",
                        "element_value": 0,
                        "structure": "slice_header",
                    }
                ],
                "variations": [{"value_display": "启用", "scope": "PPS 0"}],
                "source": "internal",
            }
        ],
    }
    assert list(validator.iter_errors(instance)), "schema 未拒绝单项 variations"


def test_coding_tools_requires_at_least_one_evidence(contract_dir: Path):
    """FR-015：无判定依据的工具项不合法。"""
    schema = json.loads((contract_dir / "coding-tools.v1.schema.json").read_text())
    validator = Draft202012Validator(schema)
    instance = {
        "schema_version": "1.0",
        "codec": "h264",
        "tools": [
            {
                "tool_id": "x",
                "name_zh": "x",
                "name_std": "x",
                "category": "entropy",
                "state": "enabled",
                "value_display": "x",
                "evidence": [],
                "source": "internal",
            }
        ],
    }
    assert list(validator.iter_errors(instance))
