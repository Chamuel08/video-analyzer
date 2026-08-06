"""SPS/PPS 已知答案断言（T050、章程 VII.3）。

硬编码期望值 —— 实现改错了测试才会失败。
期望值来自 ffprobe 与 trace_headers 的交叉确认。
"""

from __future__ import annotations

import pytest

from video_analyzer.syntax.h264.parser import parse_stream
from video_analyzer.syntax.h264.pps import parse_pps
from video_analyzer.syntax.h264.sps import parse_sps
from video_analyzer.syntax.nal_scanner import scan


def _first_sps(path):
    data = path.read_bytes()
    nal = next(n for n in scan(data) if n.nal_type == 7)
    return parse_sps(nal.rbsp_body(data), (nal.payload_offset + 1) * 8)


def _first_pps(path):
    data = path.read_bytes()
    nal = next(n for n in scan(data) if n.nal_type == 8)
    return parse_pps(nal.rbsp_body(data), (nal.payload_offset + 1) * 8)


# ------------------------------------------------------------ SPS


def test_basic_sps_known_values(fixture_path):
    sps = _first_sps(fixture_path("basic.h264"))
    assert sps.profile_idc == 100
    assert sps.profile_name == "High"
    assert sps.level_idc == 30
    assert sps.level_display == "3.0"
    assert sps.seq_parameter_set_id == 0
    assert sps.chroma_format_idc == 1
    assert sps.chroma_format_name == "4:2:0"
    assert sps.bit_depth_luma == 8
    assert sps.bit_depth_chroma == 8
    assert sps.width == 640
    assert sps.height == 480
    assert sps.pic_width_in_mbs == 40
    assert sps.height_in_mbs == 30
    assert sps.mb_count == 1200
    assert sps.frame_mbs_only_flag == 1
    assert not sps.is_field_coding_possible
    assert sps.pic_order_cnt_type == 0
    assert sps.log2_max_frame_num == 4
    assert sps.log2_max_pic_order_cnt_lsb == 6
    assert sps.max_num_ref_frames == 4
    assert sps.vui_parameters_present_flag == 1


def test_10bit_sps_known_values(fixture_path):
    sps = _first_sps(fixture_path("edge_10bit.h264"))
    assert sps.profile_idc == 110
    assert sps.profile_name == "High 10"
    assert sps.bit_depth_luma == 10
    assert sps.bit_depth_chroma == 10
    assert sps.chroma_format_idc == 1


def test_422_sps_known_values(fixture_path):
    sps = _first_sps(fixture_path("edge_422.h264"))
    assert sps.profile_idc == 122
    assert sps.profile_name == "High 4:2:2"
    assert sps.chroma_format_idc == 2
    assert sps.chroma_format_name == "4:2:2"


def test_small_resolution_sps(fixture_path):
    sps = _first_sps(fixture_path("tool_cabac.h264"))
    assert (sps.width, sps.height) == (320, 240)
    assert (sps.pic_width_in_mbs, sps.height_in_mbs) == (20, 15)


def test_ref_frames_differ_between_fixtures(fixture_path):
    """SC-005 的一半：max_num_ref_frames 必须真的不同。"""
    assert _first_sps(fixture_path("tool_ref1.h264")).max_num_ref_frames == 1
    assert _first_sps(fixture_path("tool_ref4.h264")).max_num_ref_frames == 4


# ------------------------------------------------------------ PPS


def test_basic_pps_known_values(fixture_path):
    pps = _first_pps(fixture_path("basic.h264"))
    assert pps.pic_parameter_set_id == 0
    assert pps.seq_parameter_set_id == 0
    assert pps.entropy_coding_mode_flag == 1
    assert pps.entropy_coding_name == "CABAC"
    assert pps.num_slice_groups == 1
    assert pps.pic_init_qp == 23
    assert pps.deblocking_filter_control_present_flag == 1
    assert pps.transform_8x8_mode_flag == 1
    assert pps.has_high_profile_extension


def test_cavlc_pps(fixture_path):
    pps = _first_pps(fixture_path("tool_cavlc.h264"))
    assert pps.entropy_coding_mode_flag == 0
    assert pps.entropy_coding_name == "CAVLC"


def test_8x8dct_off_pps_has_no_extension(fixture_path):
    """8x8dct 关闭 → profile 降为 Main → PPS 无 High 扩展字段。

    ``transform_8x8_mode_flag`` 为 **None（字段不存在）** 而非 0 ——
    章程 I.1：字段缺失与值为 0 是两件事。
    """
    pps = _first_pps(fixture_path("tool_8x8dct_off.h264"))
    assert pps.transform_8x8_mode_flag is None
    assert pps.pic_scaling_matrix_present_flag is None
    assert pps.second_chroma_qp_index_offset is None
    assert not pps.has_high_profile_extension

    sps = _first_sps(fixture_path("tool_8x8dct_off.h264"))
    assert sps.profile_idc == 77, "预期 x264 把 profile 降为 Main"


def test_8x8dct_on_pps_has_extension(fixture_path):
    pps = _first_pps(fixture_path("tool_8x8dct_on.h264"))
    assert pps.transform_8x8_mode_flag == 1
    assert pps.has_high_profile_extension


def test_weighted_pred_flags(fixture_path):
    assert _first_pps(fixture_path("tool_wpred_on.h264")).weighted_pred_flag == 1
    assert _first_pps(fixture_path("tool_wpred_off.h264")).weighted_pred_flag == 0


def test_multi_slice_group_count(fixture_path):
    """x264 的 slices=4 用多 slice 而非 slice group，故 num_slice_groups 仍为 1。"""
    pps = _first_pps(fixture_path("edge_multi_slice.h264"))
    assert pps.num_slice_groups == 1


# --------------------------------------------------- slice header


def test_slice_qp_computation(fixture_path):
    """SliceQPY = pic_init_qp + slice_qp_delta（§7.4.3）。"""
    result = parse_stream(fixture_path("basic.h264").read_bytes())
    pps = result.store.pps_versions[(0, 1)]
    for s in result.slices[:5]:
        qp = s.header.slice_qp(pps)
        assert 0 <= qp <= 51, f"QP 越界：{qp}"


def test_first_slice_is_idr(fixture_path):
    result = parse_stream(fixture_path("basic.h264").read_bytes())
    first = result.slices[0]
    assert first.nal_type == 5
    assert first.header.first_mb_in_slice == 0
    assert first.header.frame_type.value == "I"


def test_multi_slice_first_mb_increments(fixture_path):
    """一帧 4 个 slice：first_mb_in_slice 应为 0 与三个非零值。"""
    result = parse_stream(fixture_path("edge_multi_slice.h264").read_bytes())
    first_four = [s.header.first_mb_in_slice for s in result.slices[:4]]
    assert first_four[0] == 0
    assert all(v > 0 for v in first_four[1:])
    assert first_four == sorted(first_four)


def test_direct_mv_pred_flag_differs(fixture_path):
    """SC-005：direct_spatial_mv_pred_flag 在两条流中不同。"""
    def _flag(name):
        r = parse_stream(fixture_path(name).read_bytes())
        b_slices = [s for s in r.slices if s.header.frame_type.value == "B"]
        assert b_slices, f"{name} 无 B slice"
        return b_slices[0].header.direct_spatial_mv_pred_flag

    assert _flag("tool_direct_spatial.h264") == 1
    assert _flag("tool_direct_temporal.h264") == 0
