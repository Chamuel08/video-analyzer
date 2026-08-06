"""坏流鲁棒性（T051、SC-006、章程 II.1 与 VII.4）。

四类坏流都必须：不崩溃、产出带定位信息的结构化 issue、
语法层部分结果仍可用。
"""

from __future__ import annotations

import pytest

from video_analyzer.models.enums import ParseState, Severity
from video_analyzer.syntax.h264.parser import parse_stream
from video_analyzer.syntax.nal_scanner import scan

CORRUPT = [
    "corrupt_truncated.h264",
    "corrupt_bitflip.h264",
    "corrupt_no_sps.h264",
    "corrupt_no_idr.h264",
]


@pytest.mark.parametrize("name", CORRUPT)
def test_parse_does_not_raise(name, fixture_path):
    """SC-006 首要条款：不崩溃。"""
    parse_stream(fixture_path(name).read_bytes())


@pytest.mark.parametrize("name", CORRUPT)
def test_syntax_layer_still_produces_results(name, fixture_path):
    """章程 II：坏流的语法层结果必须仍有价值，不能整体作废。"""
    result = parse_stream(fixture_path(name).read_bytes())
    assert result.nals, "未产出任何 NAL"
    parsed = [n for n in result.nals if n.parse_state is ParseState.PARSED]
    assert parsed, f"{name} 无任何成功解析的 NAL"


@pytest.mark.parametrize("name", CORRUPT)
def test_issues_carry_location(name, fixture_path):
    """每个 issue 必须能定位（FR-011）—— 否则用户无从排查。"""
    result = parse_stream(fixture_path(name).read_bytes())
    for issue in result.issues:
        assert (
            issue.nal_index is not None
            or issue.bit_offset is not None
            or issue.byte_offset is not None
        ), f"issue {issue.code} 缺少定位信息"
        assert issue.message_zh, f"issue {issue.code} 缺少中文说明"


def test_missing_sps_reported(fixture_path):
    """缺 SPS 的流：引用不存在参数集的 slice 必须被明确上报。"""
    result = parse_stream(fixture_path("corrupt_no_sps.h264").read_bytes())
    codes = {i.code for i in result.issues}
    assert "MISSING_SPS" in codes or "MISSING_PPS" in codes, (
        f"未上报参数集缺失，实际 issue：{codes}"
    )


def test_no_idr_stream_parses_slices(fixture_path):
    """无 IDR 开头的流：slice header 仍应解析（参数集在流中重发）。"""
    result = parse_stream(fixture_path("corrupt_no_idr.h264").read_bytes())
    assert result.slices, "无 IDR 流未解析出任何 slice"


def test_truncated_stream_reports_truncation(fixture_path):
    """截断流：末尾 NAL 若可检出应上报；无论如何前面的帧要完好。"""
    result = parse_stream(fixture_path("corrupt_truncated.h264").read_bytes())
    assert len(result.slices) > 20, "截断流丢失了过多可解析 slice"


def test_bitflip_stream_still_indexes(fixture_path):
    """比特翻转：参数集若未损坏，帧索引应基本完整。"""
    result = parse_stream(fixture_path("corrupt_bitflip.h264").read_bytes())
    assert result.store.sps_count >= 1
    assert len(result.slices) > 40


@pytest.mark.parametrize("name", CORRUPT)
def test_no_critical_unhandled_exceptions_in_issues(name, fixture_path):
    """兜底 issue（PARSE_FAILED + 异常类型名）说明有未预期的崩溃路径。

    允许存在，但数量应远小于总 NAL 数 —— 若大面积出现说明解析器
    在正常路径上就在抛异常。
    """
    result = parse_stream(fixture_path(name).read_bytes())
    unexpected = [
        i for i in result.issues
        if i.code == "PARSE_FAILED" and "解析异常" in i.message_zh
    ]
    assert len(unexpected) <= len(result.nals) * 0.5, (
        f"{name} 有 {len(unexpected)} 个未预期异常（共 {len(result.nals)} NAL）："
        f"{[i.message_zh[:60] for i in unexpected[:3]]}"
    )


# ---------------------------------------------------- 人工构造的极端输入

def test_random_bytes_do_not_crash():
    import random

    rng = random.Random(999)
    for _ in range(10):
        blob = bytes(rng.randrange(256) for _ in range(2000))
        parse_stream(blob)


def test_all_zeros_does_not_crash():
    parse_stream(bytes(4096))


def test_only_start_codes_does_not_crash():
    parse_stream(b"\x00\x00\x01" * 500)


def test_empty_input():
    result = parse_stream(b"")
    assert result.nals == []


def test_single_truncated_sps():
    """SPS 只有 2 字节 —— 必须报错而非崩溃。"""
    result = parse_stream(b"\x00\x00\x01\x67\x64")
    assert result.nals
    assert result.nals[0].parse_state in (ParseState.FAILED, ParseState.PARTIAL)
    assert result.issues


def test_forbidden_bit_set_reported():
    """forbidden_zero_bit=1 的 NAL 头无效，须上报且不解析。"""
    result = parse_stream(b"\x00\x00\x01\xE7\x64\x00\x1E\x80")
    assert any(i.code == "FORBIDDEN_BIT_SET" for i in result.issues)


def test_oversized_ue_reported():
    """ue(v) 前导零过多 —— 报 INVALID_UE 而非无限循环。"""
    # SPS 头 + 大量零字节
    data = b"\x00\x00\x01\x67" + bytes(64)
    result = parse_stream(data)
    codes = {i.code for i in result.issues}
    assert codes & {"INVALID_UE", "UNEXPECTED_END", "PARSE_FAILED"}, codes


def test_scan_and_parse_agree_on_nal_count(fixture_path):
    """扫描与解析看到的 NAL 数必须一致 —— 否则有 NAL 被静默丢弃。"""
    for name in CORRUPT:
        data = fixture_path(name).read_bytes()
        assert len(parse_stream(data).nals) == len(scan(data)), name
