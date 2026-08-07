"""VVC 语法层验证（v0.4 P2、SC-401/402）。

基准是 `ffmpeg -bsf:v trace_headers` 的逐字段输出 —— 外部真值，非自证。

**必须显式 `-f vvc`**：不加时 ffmpeg 走另一条探测路径，只输出 NAL 头
一行而无逐字段，会让人误以为 CBS 不支持 VVC（踩过这个坑，见
specs/004-vvc-analysis/research.md §2）。
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.needs_ffmpeg

from video_analyzer.syntax.nal_scanner import scan  # noqa: E402
from video_analyzer.syntax.vvc.sps import parse_sps  # noqa: E402

SPS_NUT = 15

# 刻意不解的尾部字段（HRD/VUI/尾比特）——见 sps.py 的范围限定
UNPARSED_TAIL_PREFIXES = (
    "sps_timing_hrd_params_present_flag", "num_units_in_tick", "time_scale",
    "general_nal_hrd_params_present_flag", "general_vcl_hrd_params_present_flag",
    "sps_sublayer_cpb_params_present_flag", "sps_field_seq_flag",
    "sps_vui_parameters_present_flag", "sps_extension_flag",
    "rbsp_stop_one_bit", "rbsp_alignment_zero_bit",
    # HRD 的逐子层字段带下标（fixed_pic_rate_general_flag[5] 等），
    # 故按前缀匹配而非精确集合
    "fixed_pic_rate_general_flag", "fixed_pic_rate_within_cvs_flag",
    "elemental_duration_in_tc_minus1", "low_delay_hrd_flag",
    "bit_rate_value_minus1", "cpb_size_value_minus1", "cbr_flag",
    "hrd_cpb_cnt_minus1", "bit_rate_scale", "cpb_size_scale",
)


# ============================================ NAL 层


def test_nal_types_match_ffmpeg(fixture_path):
    """NAL 类型/layer_id/temporal_id 须与 trace_headers 完全一致。

    VVC 的 NAL 头布局与 HEVC 不同（type 在第二字节高 5 位），
    这条守住那个差异不被写错。
    """
    path = fixture_path("vvc_basic.266")
    ours = [
        (n.nal_type, n.nuh_layer_id, n.temporal_id)
        for n in scan(path.read_bytes(), codec="vvc")
    ]
    truth = _ffmpeg_nal_headers(path)
    assert ours == truth, f"我们 {ours[:6]}，ffmpeg {truth[:6]}"


def test_vcl_and_irap_classification(fixture_path):
    """VCL 与 IRAP 判定。

    VVC 的 VCL 是 0–11（HEVC 是 0–31）—— 套 HEVC 的表会把
    SPS(15)/PPS(16)/APS(17) 误判为 VCL。
    """
    nals = scan(fixture_path("vvc_basic.266").read_bytes(), codec="vvc")
    assert sum(1 for n in nals if n.is_vcl) == 20, "20 帧应有 20 个 VCL"
    assert sum(1 for n in nals if n.is_irap) == 1, "应只有首个 IDR 是 IRAP"
    # 参数集不得被判为 VCL
    for n in nals:
        if n.nal_type in (15, 16, 17):
            assert not n.is_vcl, f"nal_type={n.nal_type} 被误判为 VCL"


def test_access_unit_count(fixture_path):
    from video_analyzer.syntax.nal_scanner import assign_access_units

    nals = scan(fixture_path("vvc_basic.266").read_bytes(), codec="vvc")
    au = assign_access_units(nals, {}, codec="vvc")
    assert len({n.au_index for n in au if n.au_index >= 0}) == 20


# ============================================ SPS（SC-401）


def test_sps_fields_match_trace_headers(fixture_path):
    """**SC-401 的实质**：SPS 逐字段与 trace_headers 零差异。

    比对字段名与取值的有序序列 —— 顺序错一位（漏读某个标志）
    会让之后所有字段偏移，是最危险的解析缺陷。
    实测曾漏 `sps_ref_wraparound_enabled_flag`，导致其后全部工具
    标志读错，而单看某个值仍「像是合理的」。
    """
    path = fixture_path("vvc_basic.266")
    sps = _parse_sps(path)

    truth = [
        (n, v) for n, v in _ffmpeg_sps_fields(path)
        if n not in ("forbidden_zero_bit", "nal_unit_type")
        and not n.startswith("nuh_")
    ]
    ours = _flatten(sps.root)

    assert len(ours) >= 380, f"只解出 {len(ours)} 个字段，疑似提前中断"
    for i, (t, o) in enumerate(zip(truth, ours)):
        assert t == o, f"第 {i} 个字段不一致：trace={t}，我们={o}"

    # 未解的尾部必须都属 HRD/VUI/尾比特 —— 防止「悄悄少解一段工具标志」
    # 被这条测试放过。按前缀匹配，因 HRD 的逐子层字段带下标。
    for name, _v in truth[len(ours):]:
        assert name.split("[")[0].startswith(UNPARSED_TAIL_PREFIXES), (
            f"意外未解析的字段：{name}（不属 HRD/VUI/尾比特）"
        )


def test_sps_derived_values(fixture_path):
    sps = _parse_sps(fixture_path("vvc_basic.266"))
    assert (sps.width, sps.height) == (320, 240)
    assert sps.bit_depth == 10, "vvenc 默认 Main 10"
    assert sps.ctu_size == 64
    assert sps.chroma_format_zh == "4:2:0"


def test_sps_profile_tier_level(fixture_path):
    sps = _parse_sps(fixture_path("vvc_basic.266"))
    assert sps.ptl is not None
    assert sps.ptl.profile_zh == "Main 10"
    assert sps.ptl.tier_zh == "Main"
    assert sps.ptl.level_zh == "2.0", "general_level_idc=32 → level 2.0"


# ============================================ 工具开关（SC-402）


@pytest.mark.parametrize(
    ("tool", "attr"),
    [
        ("alf", "sps_alf_enabled_flag"),
        ("lmcs", "sps_lmcs_enabled_flag"),
        ("lfnst", "sps_lfnst_enabled_flag"),
        ("sbt", "sps_sbt_enabled_flag"),
        ("bdof", "sps_bdof_enabled_flag"),
        ("affine", "sps_affine_enabled_flag"),
        ("geo", "sps_gpm_enabled_flag"),
        ("mip", "sps_mip_enabled_flag"),
        ("isp", "sps_isp_enabled_flag"),
        ("sao", "sps_sao_enabled_flag"),
        ("ciip", "sps_ciip_enabled_flag"),
        ("mmvd", "sps_mmvd_enabled_flag"),
        ("dmvr", "sps_dmvr_enabled_flag"),
        ("ibc", "sps_ibc_enabled_flag"),
        ("jointcbcr", "sps_joint_cbcr_enabled_flag"),
        ("dualtree", "sps_qtbtt_dual_tree_intra_flag"),
    ],
)
def test_tool_flag_discrimination(tool, attr, fixture_path):
    """SC-402：16 组对照流的工具开关须被正确读出。

    判据要求 10 组，实际做到 16 组 —— vvenc 的开关都真实进入 SPS
    标志位（不像 SVT-AV1 会忽略大半，见 v0.3 的教训）。
    """
    on = getattr(_parse_sps(fixture_path(f"vvc_{tool}_on.266")), attr)
    off = getattr(_parse_sps(fixture_path(f"vvc_{tool}_off.266")), attr)
    assert on == 1, f"vvc_{tool}_on 的 {attr} 应为 1"
    assert off == 0, f"vvc_{tool}_off 的 {attr} 应为 0"


def test_ccalf_requires_alf(fixture_path):
    """CC-ALF 的标志只在 ALF 开启时存在（条件字段）。

    ALF 关闭的流里 sps_ccalf_enabled_flag 不出现在码流中，
    我们须报 0 而非读到错位的值。
    """
    off = _parse_sps(fixture_path("vvc_alf_off.266"))
    assert off.sps_alf_enabled_flag == 0
    assert off.sps_ccalf_enabled_flag == 0


# ============================================ 坏流（章程 I.2）


@pytest.mark.parametrize(
    "name", ["vvc_corrupt_truncated.266", "vvc_corrupt_bitflip.266"]
)
def test_corrupt_stream_scan_does_not_crash(name, fixture_path):
    """坏流的 NAL 扫描不得抛异常。"""
    nals = scan(fixture_path(name).read_bytes(), codec="vvc")
    assert nals is not None


def test_single_frame_stream(fixture_path):
    """单帧流（仅 IDR）须能解出 SPS。"""
    sps = _parse_sps(fixture_path("vvc_single_frame.266"))
    assert (sps.width, sps.height) == (320, 240)


# ============================================ 辅助


def _parse_sps(path: Path):
    data = path.read_bytes()
    nal = next(n for n in scan(data, codec="vvc") if n.nal_type == SPS_NUT)
    return parse_sps(nal.rbsp_body(data), nal.rbsp_bit_base)


def _flatten(node, out=None) -> list[tuple[str, int]]:
    """语法树 → (字段名, 取值) 的有序列表（只取叶子）。"""
    if out is None:
        out = []
    for child in node.children:
        if child.bit_length and not child.children:
            out.append((child.name, child.value))
        _flatten(child, out)
    return out


def _trace(path: Path) -> str:
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "trace", "-f", "vvc",
         "-i", str(path), "-c:v", "copy", "-bsf:v", "trace_headers",
         "-f", "null", "-"],
        capture_output=True, text=True, check=False,
    )
    return proc.stderr


def _ffmpeg_nal_headers(path: Path) -> list[tuple[int, int, int]]:
    """trace 报的 (nal_type, layer_id, temporal_id)，跳过 extradata 段。"""
    out: list[tuple[int, int, int]] = []
    for line in _trace(path).splitlines():
        if "trace_headers" not in line:
            continue
        m = re.search(
            r"nal_unit_type: (\d+)\([A-Z_]+\), nuh_layer_id: (\d+), "
            r"temporal_id: (\d+)",
            line,
        )
        if m:
            out.append(tuple(int(x) for x in m.groups()))
    # extradata 里重复的 SPS+PPS
    return out[2:]


def _ffmpeg_sps_fields(path: Path) -> list[tuple[str, int]]:
    """trace 报的 SPS 逐字段 (名, 值)。"""
    rows: list[tuple[str, int]] = []
    inside = False
    for line in _trace(path).splitlines():
        text = re.sub(r"^\[[^\]]+\]\s*", "", line).strip()
        if text == "Sequence Parameter Set":
            inside = True
            continue
        if inside and re.match(r"^[A-Z][A-Za-z ]+$", text):
            break
        if inside:
            m = re.match(r"^(\d+)\s+([a-z_0-9\[\]]+)\s+([01]+)\s*=\s*(-?\d+)$", text)
            if m:
                rows.append((m.group(2), int(m.group(4))))
    return rows
