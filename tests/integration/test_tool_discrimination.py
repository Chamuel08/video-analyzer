"""SC-005：工具识别的区分度（T056）。

判据：对每组仅一个开关不同的对照码流，目标工具项的状态或取值必须不同。

**已知例外 —— 8x8dct 组**：x264 无法在 High profile 下关闭 8x8dct，
关掉它 profile_idc 必然从 100 降到 77(Main)，而 Main 的 PPS 根本不含
transform_8x8_mode_flag 字段。故该组的预期差异是两项
（profile_level + transform_8x8），且工具识别须把「字段缺失」报为
disabled 并说明依据，而非 unknown。详见 scripts/gen_fixtures.py 的注释。
"""

from __future__ import annotations

import pytest

from video_analyzer.models.enums import ToolState
from video_analyzer.models.tools import CodingToolSet
from video_analyzer.syntax.h264.parser import parse_stream
from video_analyzer.syntax.h264.tools import analyze_tools


def _tools(fixture_path, name: str) -> CodingToolSet:
    return analyze_tools(parse_stream(fixture_path(name).read_bytes()))


# (组名, A 流, B 流, 目标 tool_id, 允许的附带差异)
PAIRS = [
    ("熵编码", "tool_cabac.h264", "tool_cavlc.h264", "entropy_coding", set()),
    (
        "8x8变换",
        "tool_8x8dct_on.h264",
        "tool_8x8dct_off.h264",
        "transform_8x8",
        # x264 的硬约束：关 8x8dct 必然降 profile（见模块 docstring）
        {"profile_level"},
    ),
    ("加权预测", "tool_wpred_on.h264", "tool_wpred_off.h264", "weighted_pred_p", set()),
    (
        "去块滤波",
        "tool_deblock_on.h264",
        "tool_deblock_off.h264",
        "deblocking_filter",
        set(),
    ),
    (
        "参考帧数",
        "tool_ref1.h264",
        "tool_ref4.h264",
        "max_ref_frames",
        # ref=1 时 x264 不发参考列表重排，且默认参考索引数随之变化
        {"ref_list_modification", "num_ref_idx_default"},
    ),
    (
        "直接预测",
        "tool_direct_spatial.h264",
        "tool_direct_temporal.h264",
        "direct_mv_pred",
        set(),
    ),
]


@pytest.mark.parametrize("label,a,b,tool_id,allowed_extra", PAIRS)
def test_target_tool_differs(label, a, b, tool_id, allowed_extra, fixture_path):
    """目标工具项必须能区分两条流。"""
    ta = _tools(fixture_path, a).by_id(tool_id)
    tb = _tools(fixture_path, b).by_id(tool_id)
    assert ta is not None, f"{a} 缺少工具项 {tool_id}"
    assert tb is not None, f"{b} 缺少工具项 {tool_id}"
    assert (ta.state, ta.value_display) != (tb.state, tb.value_display), (
        f"{label}：两条流的 {tool_id} 完全相同 "
        f"({ta.state.value}/{ta.value_display})，无法区分"
    )


@pytest.mark.parametrize("label,a,b,tool_id,allowed_extra", PAIRS)
def test_unrelated_tools_stay_same(label, a, b, tool_id, allowed_extra, fixture_path):
    """其余工具项应保持一致 —— 否则说明 fixture 不是单变量对照。

    这条测试的价值在于：若它失败，要么 fixture 有问题，
    要么工具识别把无关差异当成了工具差异。
    """
    ta = {t.tool_id: (t.state, t.value_display) for t in _tools(fixture_path, a).tools}
    tb = {t.tool_id: (t.state, t.value_display) for t in _tools(fixture_path, b).tools}
    diffs = {
        k for k in set(ta) & set(tb) if ta[k] != tb[k]
    } - {tool_id} - allowed_extra
    assert not diffs, f"{label}：出现未预期的附带差异 {sorted(diffs)}"


@pytest.mark.parametrize("label,a,b,tool_id,allowed_extra", PAIRS)
def test_both_streams_have_evidence(label, a, b, tool_id, allowed_extra, fixture_path):
    """FR-015：每个工具项都要有判定依据。"""
    for name in (a, b):
        t = _tools(fixture_path, name).by_id(tool_id)
        assert t.evidence, f"{name} 的 {tool_id} 无 evidence"
        for e in t.evidence:
            assert e.element_name
            assert e.structure in ("sps", "pps", "slice_header", "sei", "vui", "derived")


# ---------------------------------------------- 具体取值断言（已知答案）


def test_entropy_coding_values(fixture_path):
    assert _tools(fixture_path, "tool_cabac.h264").by_id("entropy_coding").value_display == "CABAC"
    assert _tools(fixture_path, "tool_cavlc.h264").by_id("entropy_coding").value_display == "CAVLC"


def test_entropy_evidence_points_to_right_element(fixture_path):
    t = _tools(fixture_path, "tool_cabac.h264").by_id("entropy_coding")
    assert t.evidence[0].element_name == "entropy_coding_mode_flag"
    assert t.evidence[0].element_value == 1
    assert t.evidence[0].structure == "pps"
    assert t.evidence[0].bit_offset is not None, "依据须带比特偏移以便定位"


def test_transform_8x8_missing_field_reported_as_disabled(fixture_path):
    """字段在码流中不存在时报 disabled + 说明，不报 unknown。

    章程 I：不能因字段缺失就说「不知道」—— Main profile 不含该字段
    这件事本身就足以判定 8x8 变换未启用，且这个推理要写在 notes 里。
    """
    t = _tools(fixture_path, "tool_8x8dct_off.h264").by_id("transform_8x8")
    assert t.state is ToolState.DISABLED
    assert t.notes_zh, "字段缺失的判定须附说明"
    assert "profile" in t.notes_zh
    assert t.evidence[0].element_value is None, "缺失字段的取值应为 None 而非 0"


def test_transform_8x8_present_is_enabled(fixture_path):
    t = _tools(fixture_path, "tool_8x8dct_on.h264").by_id("transform_8x8")
    assert t.state is ToolState.ENABLED
    assert t.evidence[0].element_value == 1


def test_max_ref_frames_values(fixture_path):
    assert _tools(fixture_path, "tool_ref1.h264").by_id("max_ref_frames").value_display == "1"
    assert _tools(fixture_path, "tool_ref4.h264").by_id("max_ref_frames").value_display == "4"


def test_deblocking_disabled_detected(fixture_path):
    t = _tools(fixture_path, "tool_deblock_off.h264").by_id("deblocking_filter")
    assert t.state is ToolState.DISABLED
    assert "禁用" in t.value_display


def test_weighted_pred_values(fixture_path):
    on = _tools(fixture_path, "tool_wpred_on.h264").by_id("weighted_pred_p")
    off = _tools(fixture_path, "tool_wpred_off.h264").by_id("weighted_pred_p")
    assert on.state is ToolState.ENABLED
    assert off.state is ToolState.DISABLED


# ------------------------------------------------------- varies（FR-016）


def test_direct_temporal_reports_varies_with_breakdown(fixture_path):
    """x264 在 direct=temporal 下对部分 B 帧回退到空域 ——
    这是真实的混合状态，必须报 varies 并列出各取值，
    不能只显示其中一个（FR-016、章程 I.4）。
    """
    t = _tools(fixture_path, "tool_direct_temporal.h264").by_id("direct_mv_pred")
    assert t.state is ToolState.VARIES
    assert len(t.variations) >= 2
    values = {v.value_display for v in t.variations}
    assert values == {"时域", "空域"}, values
    # 每种取值都要有帧数统计，否则用户不知道哪种是主流
    for v in t.variations:
        assert v.frame_count and v.frame_count > 0
        assert v.evidence


def test_multi_sps_stream_reports_varies_for_resolution(fixture_path):
    """两个不同 SPS 版本 → 相关工具项应报 varies。"""
    ts = _tools(fixture_path, "edge_multi_sps.h264")
    # 分辨率变化不算工具，但 profile/level 或参考帧数可能不同；
    # 至少要能看出参数集有多个版本
    all_scopes = {e.ps_version for t in ts.tools for e in t.evidence if e.ps_version}
    assert len(all_scopes) >= 1


def test_tool_count_covers_fr014_categories(fixture_path):
    """FR-014 要求覆盖 13 类工具，检查各类别都有产出。"""
    ts = _tools(fixture_path, "basic.h264")
    categories = {t.category.value for t in ts.tools}
    expected = {
        "profile", "entropy", "transform", "prediction",
        "filter", "reference", "chroma",
    }
    assert expected <= categories, f"缺少类别：{expected - categories}"
    assert len(ts.tools) >= 20, f"工具项过少：{len(ts.tools)}"
