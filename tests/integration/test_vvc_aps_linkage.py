"""VVC 的 APS 关联与 PH/SH 解析（v0.4 P3、SC-401/404）。

**SC-404 是 v0.4 最难的验收项**：ALF/LMCS/缩放矩阵的系数在 APS 里携带，
引用它的图像只在 PH/SH 里给一个 id。「某帧用了哪组 ALF 系数」必须
跨 NAL 关联才能回答。

关联键是 `(aps_params_type, aps_id)` 二元组 —— 三种 APS 类型的 id
空间独立，只用 id 会把 ALF 的 0 号与 LMCS 的 0 号混为一谈。
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.needs_ffmpeg

from video_analyzer.syntax.nal_scanner import scan  # noqa: E402
from video_analyzer.syntax.vvc.aps import (  # noqa: E402
    APS_TYPE_ALF,
    APS_TYPE_LMCS,
    parse_aps,
)
from video_analyzer.syntax.vvc.pps import parse_pps  # noqa: E402
from video_analyzer.syntax.vvc.slice_header import parse_slice_header  # noqa: E402
from video_analyzer.syntax.vvc.sps import parse_sps  # noqa: E402

SPS_NUT, PPS_NUT, APS_PREFIX, APS_SUFFIX = 15, 16, 17, 18


# ============================================ PPS


def test_pps_fields_match_trace_headers(fixture_path):
    """PPS 逐字段与 trace_headers 零差异（SC-401）。"""
    path = fixture_path("vvc_basic.266")
    data = path.read_bytes()
    nal = next(n for n in scan(data, codec="vvc") if n.nal_type == PPS_NUT)
    pps = parse_pps(nal.rbsp_body(data), nal.rbsp_bit_base)

    truth = _trace_struct_fields(path, "Picture Parameter Set")
    ours = _flatten(pps.root)
    assert ours, "未解出任何字段"
    for i, (t, o) in enumerate(zip(truth, ours)):
        assert t == o, f"第 {i} 个字段不一致：trace={t}，我们={o}"


def test_pps_derived_values(fixture_path):
    pps = _parse_pps(fixture_path("vvc_basic.266"))
    assert pps.init_qp == 26, "pps_init_qp_minus26=0 → init_qp 26"
    assert pps.pps_no_pic_partition_flag == 1
    assert pps.pps_num_tiles == 1


# ============================================ APS


def test_aps_fields_match_trace_headers(fixture_path):
    """APS 逐字段与 trace_headers 零差异（SC-401）。

    APS 里 ALF 系数有上百个（alf_luma_coeff_abs/sign 各 12×N），
    位宽还依赖前面的 filters_signalled —— 是最容易读错位的结构。
    """
    path = fixture_path("vvc_basic.266")
    data = path.read_bytes()
    nal = next(n for n in scan(data, codec="vvc") if n.nal_type == APS_PREFIX)
    aps = parse_aps(nal.rbsp_body(data), nal.rbsp_bit_base)

    truth = _trace_struct_fields(path, "Prefix Adaptation parameter set")
    ours = _flatten(aps.root)
    assert len(ours) > 100, f"只解出 {len(ours)} 个字段，ALF 系数疑似漏读"
    for i, (t, o) in enumerate(zip(truth, ours)):
        assert t == o, f"第 {i} 个字段不一致：trace={t}，我们={o}"


def test_aps_type_and_key(fixture_path):
    """关联键必须含类型 —— 三种 APS 的 id 空间独立。"""
    aps = _first_aps(fixture_path("vvc_basic.266"))
    assert aps.aps_params_type == APS_TYPE_ALF
    assert aps.key == (APS_TYPE_ALF, aps.aps_adaptation_parameter_set_id)
    assert aps.type_label_zh == "ALF 自适应环路滤波"


def test_alf_data_contents(fixture_path):
    aps = _first_aps(fixture_path("vvc_basic.266"))
    assert aps.alf is not None
    assert aps.alf.alf_luma_filter_signal_flag == 1
    assert aps.alf.luma_filter_count == 3, "实测该 APS 有 3 组亮度滤波器"
    assert "亮度 3 组" in aps.alf.summary_zh


def test_alf_and_lmcs_ids_do_not_collide():
    """同 id、不同类型的两个 APS 必须是不同的键。

    这是「关联键必须含类型」的直接检验 —— 若只用 id，
    ALF 的 0 号会被 LMCS 的 0 号覆盖。
    """
    from video_analyzer.syntax.vvc.aps import Aps

    alf = Aps(aps_params_type=APS_TYPE_ALF, aps_adaptation_parameter_set_id=0,
              aps_chroma_present_flag=1)
    lmcs = Aps(aps_params_type=APS_TYPE_LMCS, aps_adaptation_parameter_set_id=0,
               aps_chroma_present_flag=1)
    assert alf.key != lmcs.key


# ============================================ Slice Header


def test_all_slice_headers_parse(fixture_path):
    """20 个 slice header 全部解析成功。

    VVC 的 PH 可内嵌在 SH 里（vvenc 默认如此），且 intra/inter
    两条路径的字段集不同 —— 任一条写错都会在此暴露。
    """
    headers = _all_slice_headers(fixture_path("vvc_basic.266"))
    assert len(headers) == 20, f"只解出 {len(headers)} 个 slice header"


def test_slice_types(fixture_path):
    """首帧是 I 切片，其余是 B 切片（vvenc 的默认 GOP 结构）。"""
    headers = _all_slice_headers(fixture_path("vvc_basic.266"))
    assert headers[0].slice_type_zh == "I 切片"
    assert headers[0].is_irap, "IDR_W_RADL 应是 IRAP"
    assert any(h.slice_type_zh == "B 切片" for h in headers[1:])


def test_picture_header_embedded_in_slice_header(fixture_path):
    """vvenc 默认把 PH 内嵌在 SH 里。"""
    headers = _all_slice_headers(fixture_path("vvc_basic.266"))
    assert all(h.sh_picture_header_in_slice_header_flag == 1 for h in headers)


def test_poc_lsb_varies(fixture_path):
    """POC LSB 须逐帧不同 —— 全相同说明字段读错位置。"""
    headers = _all_slice_headers(fixture_path("vvc_basic.266"))
    assert len({h.ph_pic_order_cnt_lsb for h in headers}) > 5


# ============================================ SC-404 的实质


def test_aps_references_resolve_to_parsed_aps(fixture_path):
    """**SC-404**：帧引用的 APS id 必须能解析到实际的 APS 内容。

    这条流有两个 ALF APS（id=7 与 id=6），被不同帧引用。
    若关联错误，会把某帧的 ALF 系数报成另一组的。
    """
    path = fixture_path("vvc_basic.266")
    store, refs = _build_linkage(path)

    assert len(store) >= 2, f"应有至少 2 个 APS，实际 {len(store)}"
    referenced = {k for keys in refs for k in keys}
    assert referenced, "没有任何帧引用 APS"

    missing = referenced - set(store)
    assert not missing, f"这些被引用的 APS 未找到：{missing}"


def test_different_aps_have_different_contents(fixture_path):
    """两个 APS 的内容必须各自解析，不能套用第一个。

    实测 id=7 有「亮度 3 组、色度 1 组」，id=6 只有「色度 1 组」——
    若关联实现偷懒复用第一个，这条会失败。
    """
    store, _refs = _build_linkage(fixture_path("vvc_basic.266"))
    summaries = {k: a.summary_zh for k, a in store.items()}
    assert len(set(summaries.values())) >= 2, (
        f"两个 APS 的摘要相同，疑似未各自解析：{summaries}"
    )


def test_frames_without_alf_reference_no_aps(fixture_path):
    """ALF 关闭的帧不应引用任何 ALF APS。

    实测该流里部分 B 帧 sh_alf_enabled_flag=0 —— 它们不该
    「继承」上一帧的 APS 引用（那是 v0.1 就定的：不猜）。
    """
    headers = _all_slice_headers(fixture_path("vvc_basic.266"))
    off = [h for h in headers if not h.sh_alf_enabled_flag]
    assert off, "该 fixture 应含 ALF 关闭的帧"
    for h in off:
        alf_keys = [k for k in h.aps_refs.keys() if k[0] == APS_TYPE_ALF]
        assert not alf_keys, "ALF 关闭的帧不应引用 ALF APS"


def test_aps_reference_keys_deduplicated(fixture_path):
    """同一 APS 被多个字段引用时只出现一次。

    实测 luma 与 chroma 常指向同一 id —— 重复会让「本帧用了几个 APS」
    的统计虚高。
    """
    headers = _all_slice_headers(fixture_path("vvc_basic.266"))
    for h in headers:
        keys = h.aps_refs.keys()
        assert len(keys) == len(set(keys)), f"键有重复：{keys}"


# ============================================ 辅助


def _parse_pps(path: Path):
    data = path.read_bytes()
    nal = next(n for n in scan(data, codec="vvc") if n.nal_type == PPS_NUT)
    return parse_pps(nal.rbsp_body(data), nal.rbsp_bit_base)


def _first_aps(path: Path):
    data = path.read_bytes()
    nal = next(n for n in scan(data, codec="vvc") if n.nal_type == APS_PREFIX)
    return parse_aps(nal.rbsp_body(data), nal.rbsp_bit_base)


def _parse_sets(path: Path):
    data = path.read_bytes()
    nals = scan(data, codec="vvc")
    sps_nal = next(n for n in nals if n.nal_type == SPS_NUT)
    pps_nal = next(n for n in nals if n.nal_type == PPS_NUT)
    sps = parse_sps(sps_nal.rbsp_body(data), sps_nal.rbsp_bit_base)
    pps = parse_pps(pps_nal.rbsp_body(data), pps_nal.rbsp_bit_base)
    return data, nals, sps, pps


def _all_slice_headers(path: Path) -> list:
    data, nals, sps, pps = _parse_sets(path)
    out = []
    for n in nals:
        if not n.is_vcl:
            continue
        out.append(
            parse_slice_header(
                n.rbsp_body(data), n.rbsp_bit_base,
                nal_type=n.nal_type, sps=sps, pps=pps,
            )
        )
    return out


def _build_linkage(path: Path):
    """建立 APS 仓库与逐帧引用列表。"""
    data, nals, sps, pps = _parse_sets(path)
    store: dict[tuple[int, int], object] = {}
    refs: list[list[tuple[int, int]]] = []
    for n in nals:
        if n.nal_type in (APS_PREFIX, APS_SUFFIX):
            aps = parse_aps(n.rbsp_body(data), n.rbsp_bit_base)
            store[aps.key] = aps
        elif n.is_vcl:
            sh = parse_slice_header(
                n.rbsp_body(data), n.rbsp_bit_base,
                nal_type=n.nal_type, sps=sps, pps=pps,
            )
            refs.append(sh.aps_refs.keys())
    return store, refs


def _flatten(node, out=None) -> list[tuple[str, int]]:
    if out is None:
        out = []
    for child in node.children:
        if child.bit_length and not child.children:
            out.append((child.name, child.value))
        _flatten(child, out)
    return out


def _trace_struct_fields(path: Path, struct: str) -> list[tuple[str, int]]:
    """取 trace_headers 中某结构的字段序列（跳过 NAL 头字段）。"""
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "trace", "-f", "vvc",
         "-i", str(path), "-c:v", "copy", "-bsf:v", "trace_headers",
         "-f", "null", "-"],
        capture_output=True, text=True, check=False,
    )
    inside = False
    rows: list[tuple[str, int]] = []
    for line in proc.stderr.splitlines():
        text = re.sub(r"^\[[^\]]+\]\s*", "", line).strip()
        if text == struct:
            inside = True
            continue
        if inside and re.match(r"^[A-Z][A-Za-z ]+$", text):
            break
        if inside:
            m = re.match(
                r"^(\d+)\s+([a-z_0-9\[\]]+)\s+([01]+)\s*=\s*(-?\d+)$", text
            )
            if m and m.group(2) not in ("forbidden_zero_bit", "nal_unit_type") \
                    and not m.group(2).startswith("nuh_"):
                rows.append((m.group(2), int(m.group(4))))
    return rows
