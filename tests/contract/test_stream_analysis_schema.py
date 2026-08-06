"""流分析 JSON 导出符合契约（T115、SC-008）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from video_analyzer.core.session import AnalysisSession
from video_analyzer.export.json_export import build_report, write_report

pytestmark = pytest.mark.needs_ffmpeg

SCHEMA_FILES = (
    "stream-analysis.v1.schema.json",
    "coding-tools.v1.schema.json",
    "block-info.v1.schema.json",
)


@pytest.fixture(scope="module")
def validator(contract_dir: Path) -> Draft202012Validator:
    schemas = {
        name: json.loads((contract_dir / name).read_text())
        for name in SCHEMA_FILES
    }
    registry = Registry().with_resources(
        [(n, Resource.from_contents(s)) for n, s in schemas.items()]
    )
    return Draft202012Validator(
        schemas["stream-analysis.v1.schema.json"], registry=registry
    )


def _session(path: Path, tmp_path: Path) -> AnalysisSession:
    s = AnalysisSession.open(path, es_out=tmp_path / "es.h264")
    s.build_index()
    return s


@pytest.mark.parametrize(
    "name",
    [
        "basic.mp4",
        "basic.h264",
        "basic.ts",
        "edge_multi_sps.h264",
        "edge_multi_slice.h264",
        "edge_single_frame.h264",
        "corrupt_no_sps.h264",
        "corrupt_truncated.h264",
        "edge_10bit.h264",
    ],
)
def test_report_passes_schema(name, fixture_path, tmp_path, validator):
    """SC-008：导出 JSON 100% 通过 schema 校验。"""
    session = _session(fixture_path(name), tmp_path)
    report = build_report(session)
    errors = sorted(validator.iter_errors(report), key=lambda e: list(e.path))
    assert not errors, [
        f"{list(e.path)}: {e.message[:120]}" for e in errors[:5]
    ]


def test_report_is_json_serializable(fixture_path, tmp_path):
    """含中文与 None 值也要能序列化。"""
    session = _session(fixture_path("basic.mp4"), tmp_path)
    report = build_report(session)
    text = json.dumps(report, ensure_ascii=False)
    assert json.loads(text) == report


def test_atomic_write_leaves_no_temp_files(fixture_path, tmp_path):
    """原子写出：成功后目录里不应残留 .tmp。"""
    session = _session(fixture_path("basic.mp4"), tmp_path)
    out = tmp_path / "report.json"
    write_report(session, out)
    assert out.exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_capabilities_section_reports_layers(fixture_path, tmp_path):
    """capabilities 让消费者知道数据完整度（章程 IV.2）。"""
    session = _session(fixture_path("basic.mp4"), tmp_path)
    caps = build_report(session)["capabilities"]
    assert set(caps) == {"syntax", "pixel", "block"}
    assert caps["syntax"]["availability"] == "available"


def test_bare_stream_timestamps_unavailable_in_report(fixture_path, tmp_path):
    """裸流：时间戳如实标为不可用，pts 为 null（章程 I.1）。"""
    session = _session(fixture_path("basic.h264"), tmp_path)
    report = build_report(session)
    assert report["elementary_stream"]["timestamps"]["availability"] != "available"
    assert all(e["pts"] is None for e in report["frame_index"])


def test_container_stream_has_timestamps(fixture_path, tmp_path):
    session = _session(fixture_path("basic.mp4"), tmp_path)
    report = build_report(session)
    assert report["elementary_stream"]["timestamps"]["availability"] == "available"
    assert report["frame_index"][0]["pts"] is not None


def test_parameter_set_versions_exported(fixture_path, tmp_path):
    """多 SPS 共用 id 时，各版本都要导出（FR-012）。"""
    session = _session(fixture_path("edge_multi_sps.h264"), tmp_path)
    report = build_report(session)
    sps = [p for p in report["parameter_sets"] if p["kind"] == "sps"]
    assert len(sps) == 2
    assert {p["version"] for p in sps} == {1, 2}
    # 两个版本的分辨率不同
    widths = {p["elements"]["pic_width_in_mbs_minus1"] for p in sps}
    assert len(widths) == 2


def test_frame_index_references_parameter_set_version(fixture_path, tmp_path):
    """帧引用 (ps_id, version) 二元组而非仅 id。"""
    session = _session(fixture_path("edge_multi_sps.h264"), tmp_path)
    report = build_report(session)
    refs = {tuple(e["sps_ref"]) for e in report["frame_index"] if e["sps_ref"]}
    assert len(refs) == 2, f"应引用两个 SPS 版本，实际 {refs}"


def test_issues_exported_with_location(fixture_path, tmp_path):
    """坏流的 issue 必须带定位信息（FR-011）。"""
    session = _session(fixture_path("corrupt_no_sps.h264"), tmp_path)
    report = build_report(session)
    assert report["issues"]
    for issue in report["issues"]:
        assert issue["message_zh"]
        assert any(
            issue.get(k) is not None
            for k in ("frame_number", "nal_index", "bit_offset", "byte_offset")
        )


def test_statistics_section_complete(fixture_path, tmp_path):
    session = _session(fixture_path("basic.mp4"), tmp_path)
    stats = build_report(session)["statistics"]
    assert stats["frame_count"] == 60
    assert stats["gop_summary"]["gop_count"] == 4
    assert stats["avg_bitrate_bps"] is not None


def test_bare_stream_bitrate_null(fixture_path, tmp_path):
    """裸流有帧率（来自 SPS VUI）故码率可算；若无帧率则应为 null。

    这里验证的是「有就给、没有就 null」的逻辑成立。
    """
    session = _session(fixture_path("basic.h264"), tmp_path)
    stats = build_report(session)["statistics"]
    if session.track.frame_rate is None:
        assert stats["avg_bitrate_bps"] is None
    else:
        assert stats["avg_bitrate_bps"] is not None


def test_light_index_reports_empty_tools(fixture_path, tmp_path, validator):
    """轻量索引：工具清单为空且 capabilities 说明原因，不是假装有数据。"""
    from video_analyzer.core.index_builder import build_index

    session = AnalysisSession.open(
        fixture_path("basic.mp4"), es_out=tmp_path / "es.h264"
    )
    session.index = build_index(session.es, light=True)
    report = build_report(session)
    assert report["coding_tools"]["tools"] == []
    assert report["capabilities"]["syntax"]["reason_zh"]
    assert not list(validator.iter_errors(report))
