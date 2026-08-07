"""VVC 工具识别与端到端接入（v0.4 P4、SC-402）。

VVC 是四标准里工具最多的 —— 实测识别出 54 项，超过 spec 预估的 40+。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.needs_ffmpeg

from video_analyzer.syntax.vvc.parser import parse_stream  # noqa: E402
from video_analyzer.syntax.vvc.tools import analyze_tools  # noqa: E402


# ============================================ 解析结果


def test_parse_stream_yields_all_parameter_sets(fixture_path):
    result = parse_stream(fixture_path("vvc_basic.266").read_bytes())
    assert len(result.sps_list) == 1
    assert len(result.pps_list) == 1
    assert len(result.aps_list) == 2, "该流有两个 ALF APS"
    assert len(result.slices) == 20


def test_clean_stream_has_no_issues(fixture_path):
    """正常流不应报任何问题 —— 误报会淹没真问题。"""
    result = parse_stream(fixture_path("vvc_basic.266").read_bytes())
    assert not result.issues, [
        getattr(i, "message_zh", i) for i in result.issues[:5]
    ]


def test_aps_linked_to_slices(fixture_path):
    """引用 APS 的切片须带上已解析的 APS 对象（SC-404）。"""
    result = parse_stream(fixture_path("vvc_basic.266").read_bytes())
    with_aps = [s for s in result.slices if s.aps_used]
    assert with_aps, "应有切片引用 APS"
    for s in with_aps:
        assert len(s.aps_used) == len(s.header.aps_refs.keys())


# ============================================ 工具清单


def test_tool_count_exceeds_spec_estimate(fixture_path):
    """spec 预估 40+ 项，实测 54 项。

    这条守的是「工具表别被误删一大段」—— VVC 的价值正在工具数量。
    """
    tools = _tools(fixture_path("vvc_basic.266"))
    assert len(tools) >= 40, f"只识别出 {len(tools)} 项，spec 要求 40+"


def test_all_tools_have_chinese_names(fixture_path):
    """章程 VIII：中文优先。

    允许少数纯 ASCII 名 —— 「Profile / Tier / Level」是行业通用术语，
    强行译成中文反而不利于读码流的人对照规范。H.264 的同名项也是
    纯 ASCII（`Profile / Level`），此处保持一致。

    但绝大多数（≥90%）必须有中文，否则就是中文表没写完。
    """
    tools = _tools(fixture_path("vvc_basic.266"))
    ascii_only = [t.tool_id for t in tools if t.name_zh.isascii()]

    for t in tools:
        assert t.name_zh, f"{t.tool_id} 缺中文名"

    ratio = 1 - len(ascii_only) / len(tools)
    assert ratio >= 0.9, (
        f"只有 {ratio:.0%} 的工具名含中文，这些是纯 ASCII：{ascii_only}"
    )


def test_every_tool_carries_evidence(fixture_path):
    """章程 I.1：每项都须有语法元素证据，不能凭空断言。"""
    for t in _tools(fixture_path("vvc_basic.266")):
        assert t.evidence, f"{t.tool_id} 无证据支撑"


def test_vvc_specific_tools_present(fixture_path):
    """VVC 特有工具须在清单里 —— 缺了说明识别不完整。"""
    ids = {t.tool_id for t in _tools(fixture_path("vvc_basic.266"))}
    for tool_id in (
        # 划分
        "ctu_size", "dual_tree", "mtt_depth_intra_luma", "virtual_boundaries",
        # 帧内
        "mip", "cclm", "isp", "mrl", "ibc", "palette", "bdpcm",
        # 帧间
        "affine", "sbtmvp", "amvr", "bdof", "dmvr", "gpm", "ciip",
        "mmvd", "smvd",
        # 变换量化
        "mts", "lfnst", "sbt", "dep_quant", "joint_cbcr", "scaling_list",
        # 滤波
        "sao", "alf", "ccalf", "lmcs",
        # 其它
        "gdr", "rpr", "subpicture",
    ):
        assert tool_id in ids, f"缺 VVC 特有工具 {tool_id}"


def test_tools_are_categorised(fixture_path):
    """40+ 项必须分类 —— 平铺的清单不可用（SC-405 的前提）。"""
    tools = _tools(fixture_path("vvc_basic.266"))
    categories = {t.category for t in tools}
    assert len(categories) >= 5, f"只用了 {len(categories)} 个分类"


# ============================================ 对照流（SC-402）


@pytest.mark.parametrize(
    ("tool_id", "fixture_prefix"),
    [
        ("alf", "vvc_alf"),
        ("lmcs", "vvc_lmcs"),
        ("lfnst", "vvc_lfnst"),
        ("sbt", "vvc_sbt"),
        ("bdof", "vvc_bdof"),
        ("affine", "vvc_affine"),
        ("gpm", "vvc_geo"),
        ("mip", "vvc_mip"),
        ("isp", "vvc_isp"),
        ("sao", "vvc_sao"),
        ("ciip", "vvc_ciip"),
        ("mmvd", "vvc_mmvd"),
        ("dmvr", "vvc_dmvr"),
        ("ibc", "vvc_ibc"),
        ("joint_cbcr", "vvc_jointcbcr"),
        ("dual_tree", "vvc_dualtree"),
    ],
)
def test_tool_discrimination(tool_id, fixture_prefix, fixture_path):
    """SC-402：16 组对照流须被工具识别正确区分（判据要求 10 组）。

    这是端到端的检验 —— 从码流经 parse_stream 到 analyze_tools 的
    整条链路，而非只看 SPS 字段。
    """
    on = _tool_state(fixture_path(f"{fixture_prefix}_on.266"), tool_id)
    off = _tool_state(fixture_path(f"{fixture_prefix}_off.266"), tool_id)
    assert on == "enabled", f"{fixture_prefix}_on 的 {tool_id} 应报启用"
    assert off == "disabled", f"{fixture_prefix}_off 的 {tool_id} 应报禁用"


# ============================================ 端到端（session）


@pytest.mark.parametrize(
    "name",
    ["vvc_basic.266", "vvc_basic.mp4", "vvc_basic.ts", "vvc_basic.mkv"],
)
def test_session_opens_all_containers(name, fixture_path, tmp_path):
    """四种容器进来结果须一致。

    mkv 曾整个失败：PyAV 对 Matroska+VVC 拿不到 codec_context，
    而 backend 在 PyAV 失败时直接抛错、没回退到 ffmpeg ——
    用户会看到一个本可避免的「不支持」。现已改为真回退。
    """
    from video_analyzer.core.session import AnalysisSession

    session = AnalysisSession.open(
        fixture_path(name), es_out=tmp_path / f"es_{name}.266"
    )
    session.build_index()
    entries = session.index.entries

    assert session.frame_count == 20, f"{name} 解出 {session.frame_count} 帧"
    assert sum(1 for e in entries if e.is_idr) == 1, "应有 1 个 IRAP"
    assert all(e.display_order is not None for e in entries), "显示顺序不得为 None"
    assert entries[0].frame_type.value == "I"
    assert entries[0].slice_qp is not None, "切片 QP 应可得"


def test_registry_dispatches_vvc():
    """registry 须能分派 vvc —— 漏注册会在运行时才发现。"""
    from video_analyzer.syntax import registry

    assert "vvc" in registry.supported_codecs()
    backend = registry.get("vvc")
    assert backend.codec == "vvc"
    # IRAP 判定：IDR_W_RADL(7) 是，STSA(1) 与 GDR(10) 不是
    assert backend.is_irap(nal_type=7, header=None)
    assert not backend.is_irap(nal_type=1, header=None)
    assert not backend.is_irap(nal_type=10, header=None), "GDR 不是随机接入点"


# ============================================ 坏流（章程 I.2）


@pytest.mark.parametrize(
    "name", ["vvc_corrupt_truncated.266", "vvc_corrupt_bitflip.266"]
)
def test_corrupt_stream_does_not_crash(name, fixture_path):
    """坏流须报问题而非抛异常。"""
    result = parse_stream(fixture_path(name).read_bytes())
    assert result is not None


def test_empty_input(fixture_path):
    result = parse_stream(b"")
    assert result is not None
    assert not result.slices


# ============================================ 辅助


def _tools(path: Path):
    return analyze_tools(parse_stream(path.read_bytes())).tools


def _tool_state(path: Path, tool_id: str) -> str | None:
    for t in _tools(path):
        if t.tool_id == tool_id:
            return t.state.value
    return None
