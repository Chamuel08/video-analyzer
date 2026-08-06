"""HEVC VUI 与 HRD（附录 E）。

与 H.264 的 VUI 结构相近但不同（多了 default_display_window、
neutral_chroma_indication 等），故独立实现。
"""

from __future__ import annotations

from video_analyzer.syntax.tree import TreeBuilder

EXTENDED_SAR = 255


def parse_hrd_parameters(
    tb: TreeBuilder, *, common_inf_present: bool, max_sub_layers_minus1: int
) -> None:
    """hrd_parameters（§E.2.2）。"""
    with tb.structure("hrd_parameters"):
        nal_hrd = vcl_hrd = 0
        sub_pic_present = 0
        if common_inf_present:
            nal_hrd = tb.flag("nal_hrd_parameters_present_flag")
            vcl_hrd = tb.flag("vcl_hrd_parameters_present_flag")
            if nal_hrd or vcl_hrd:
                sub_pic_present = tb.flag("sub_pic_hrd_params_present_flag")
                if sub_pic_present:
                    tb.u("tick_divisor_minus2", 8)
                    tb.u("du_cpb_removal_delay_increment_length_minus1", 5)
                    tb.flag("sub_pic_cpb_params_in_pic_timing_sei_flag")
                    tb.u("dpb_output_delay_du_length_minus1", 5)
                tb.u("bit_rate_scale", 4)
                tb.u("cpb_size_scale", 4)
                if sub_pic_present:
                    tb.u("cpb_size_du_scale", 4)
                tb.u("initial_cpb_removal_delay_length_minus1", 5)
                tb.u("au_cpb_removal_delay_length_minus1", 5)
                tb.u("dpb_output_delay_length_minus1", 5)

        for i in range(max_sub_layers_minus1 + 1):
            fixed_rate_general = tb.flag(f"fixed_pic_rate_general_flag[{i}]")
            fixed_rate_within_cvs = 1
            if not fixed_rate_general:
                fixed_rate_within_cvs = tb.flag(
                    f"fixed_pic_rate_within_cvs_flag[{i}]"
                )
            low_delay = 0
            if fixed_rate_within_cvs:
                tb.ue(f"elemental_duration_in_tc_minus1[{i}]")
            else:
                low_delay = tb.flag(f"low_delay_hrd_flag[{i}]")
            cpb_cnt_minus1 = 0
            if not low_delay:
                cpb_cnt_minus1 = tb.ue(f"cpb_cnt_minus1[{i}]")
            for kind, present in (("nal", nal_hrd), ("vcl", vcl_hrd)):
                if not present:
                    continue
                with tb.structure(f"{kind}_sub_layer_hrd_parameters[{i}]"):
                    for j in range(cpb_cnt_minus1 + 1):
                        tb.ue(f"bit_rate_value_minus1[{j}]")
                        tb.ue(f"cpb_size_value_minus1[{j}]")
                        if sub_pic_present:
                            tb.ue(f"cpb_size_du_value_minus1[{j}]")
                            tb.ue(f"bit_rate_du_value_minus1[{j}]")
                        tb.flag(f"cbr_flag[{j}]")


def parse_vui(tb: TreeBuilder, *, max_sub_layers_minus1: int) -> None:
    """vui_parameters（§E.2.1）。"""
    with tb.structure("vui_parameters"):
        if tb.flag("aspect_ratio_info_present_flag"):
            idc = tb.u("aspect_ratio_idc", 8)
            if idc == EXTENDED_SAR:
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

        tb.flag("neutral_chroma_indication_flag")
        tb.flag("field_seq_flag")
        tb.flag("frame_field_info_present_flag")

        if tb.flag("default_display_window_flag"):
            tb.ue("def_disp_win_left_offset")
            tb.ue("def_disp_win_right_offset")
            tb.ue("def_disp_win_top_offset")
            tb.ue("def_disp_win_bottom_offset")

        if tb.flag("vui_timing_info_present_flag"):
            tb.u("vui_num_units_in_tick", 32)
            tb.u("vui_time_scale", 32)
            if tb.flag("vui_poc_proportional_to_timing_flag"):
                tb.ue("vui_num_ticks_poc_diff_one_minus1")
            if tb.flag("vui_hrd_parameters_present_flag"):
                parse_hrd_parameters(
                    tb,
                    common_inf_present=True,
                    max_sub_layers_minus1=max_sub_layers_minus1,
                )

        if tb.flag("bitstream_restriction_flag"):
            tb.flag("tiles_fixed_structure_flag")
            tb.flag("motion_vectors_over_pic_boundaries_flag")
            tb.flag("restricted_ref_pic_lists_flag")
            tb.ue("min_spatial_segmentation_idc")
            tb.ue("max_bytes_per_pic_denom")
            tb.ue("max_bits_per_min_cu_denom")
            tb.ue("log2_max_mv_length_horizontal")
            tb.ue("log2_max_mv_length_vertical")
