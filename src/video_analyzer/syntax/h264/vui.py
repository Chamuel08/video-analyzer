"""VUI 与 HRD 解析（H.264 附录 E）。"""

from __future__ import annotations

from video_analyzer.syntax.tree import TreeBuilder

# aspect_ratio_idc == 255 时后跟显式的 sar_width/sar_height
EXTENDED_SAR = 255


def parse_hrd(tb: TreeBuilder, name: str) -> None:
    """hrd_parameters（§E.1.2）。"""
    with tb.structure(name):
        cpb_cnt_minus1 = tb.ue("cpb_cnt_minus1")
        tb.u("bit_rate_scale", 4)
        tb.u("cpb_size_scale", 4)
        for i in range(cpb_cnt_minus1 + 1):
            tb.ue(f"bit_rate_value_minus1[{i}]")
            tb.ue(f"cpb_size_value_minus1[{i}]")
            tb.flag(f"cbr_flag[{i}]")
        tb.u("initial_cpb_removal_delay_length_minus1", 5)
        tb.u("cpb_removal_delay_length_minus1", 5)
        tb.u("dpb_output_delay_length_minus1", 5)
        tb.u("time_offset_length", 5)


def parse_vui(tb: TreeBuilder) -> None:
    """vui_parameters（§E.1.1）。"""
    with tb.structure("vui_parameters"):
        if tb.flag("aspect_ratio_info_present_flag"):
            aspect_ratio_idc = tb.u("aspect_ratio_idc", 8)
            if aspect_ratio_idc == EXTENDED_SAR:
                tb.u("sar_width", 16)
                tb.u("sar_height", 16)

        if tb.flag("overscan_info_present_flag"):
            tb.flag("overscan_appropriate_flag")

        if tb.flag("video_signal_type_present_flag"):
            tb.u("video_format", 3)
            tb.flag("video_full_range_flag")
            if tb.flag("colour_description_present_flag"):
                tb.u("colour_primaries", 8)
                tb.u("transfer_characteristics", 8)
                tb.u("matrix_coefficients", 8)

        if tb.flag("chroma_loc_info_present_flag"):
            tb.ue("chroma_sample_loc_type_top_field")
            tb.ue("chroma_sample_loc_type_bottom_field")

        if tb.flag("timing_info_present_flag"):
            tb.u("num_units_in_tick", 32)
            tb.u("time_scale", 32)
            tb.flag("fixed_frame_rate_flag")

        nal_hrd = tb.flag("nal_hrd_parameters_present_flag")
        if nal_hrd:
            parse_hrd(tb, "nal_hrd_parameters")

        vcl_hrd = tb.flag("vcl_hrd_parameters_present_flag")
        if vcl_hrd:
            parse_hrd(tb, "vcl_hrd_parameters")

        if nal_hrd or vcl_hrd:
            tb.flag("low_delay_hrd_flag")

        tb.flag("pic_struct_present_flag")

        if tb.flag("bitstream_restriction_flag"):
            tb.flag("motion_vectors_over_pic_boundaries_flag")
            tb.ue("max_bytes_per_pic_denom")
            tb.ue("max_bits_per_mb_denom")
            tb.ue("log2_max_mv_length_horizontal")
            tb.ue("log2_max_mv_length_vertical")
            tb.ue("max_num_reorder_frames")
            tb.ue("max_dec_frame_buffering")
