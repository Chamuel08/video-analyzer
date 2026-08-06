"""PPS 解析（T042、H.264 §7.3.2.2）。

难点：PPS 尾部的 High profile 扩展字段（``transform_8x8_mode_flag`` 等）
是否存在，取决于 ``more_rbsp_data()`` 而非某个标志位 ——
这是 H.264 里少数需要「看还有没有数据」来决定是否继续读的地方。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.h264.scaling_list import parse_scaling_matrices
from video_analyzer.syntax.tree import TreeBuilder


@dataclass(frozen=True)
class Pps:
    """PPS 关键字段。"""

    pic_parameter_set_id: int
    seq_parameter_set_id: int
    entropy_coding_mode_flag: int
    bottom_field_pic_order_in_frame_present_flag: int
    num_slice_groups: int
    slice_group_map_type: int | None
    num_ref_idx_l0_default_active: int
    num_ref_idx_l1_default_active: int
    weighted_pred_flag: int
    weighted_bipred_idc: int
    pic_init_qp: int
    pic_init_qs: int
    chroma_qp_index_offset: int
    deblocking_filter_control_present_flag: int
    constrained_intra_pred_flag: int
    redundant_pic_cnt_present_flag: int
    transform_8x8_mode_flag: int | None
    """None 表示该字段在码流中不存在（Main/Baseline profile）——
    与「存在且为 0」是两件事（章程 I.1）。"""
    pic_scaling_matrix_present_flag: int | None
    second_chroma_qp_index_offset: int | None
    root: SyntaxNode

    @property
    def entropy_coding_name(self) -> str:
        return "CABAC" if self.entropy_coding_mode_flag else "CAVLC"

    @property
    def has_high_profile_extension(self) -> bool:
        return self.transform_8x8_mode_flag is not None


def parse_pps(rbsp_body: bytes, base_bit_offset: int) -> Pps:
    """解析 PPS RBSP（不含 NAL 头字节）。"""
    rbsp = extract_rbsp(rbsp_body)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    with tb.structure("pic_parameter_set_rbsp"):
        pps_id = tb.ue("pic_parameter_set_id")
        sps_id = tb.ue("seq_parameter_set_id")
        entropy_coding_mode_flag = tb.flag("entropy_coding_mode_flag")
        bottom_field_flag = tb.flag("bottom_field_pic_order_in_frame_present_flag")
        num_slice_groups_minus1 = tb.ue("num_slice_groups_minus1")

        slice_group_map_type: int | None = None
        if num_slice_groups_minus1 > 0:
            slice_group_map_type = tb.ue("slice_group_map_type")
            if slice_group_map_type == 0:
                for i in range(num_slice_groups_minus1 + 1):
                    tb.ue(f"run_length_minus1[{i}]")
            elif slice_group_map_type == 2:
                for i in range(num_slice_groups_minus1):
                    tb.ue(f"top_left[{i}]")
                    tb.ue(f"bottom_right[{i}]")
            elif slice_group_map_type in (3, 4, 5):
                tb.flag("slice_group_change_direction_flag")
                tb.ue("slice_group_change_rate_minus1")
            elif slice_group_map_type == 6:
                pic_size_in_map_units_minus1 = tb.ue("pic_size_in_map_units_minus1")
                bits = max(1, (num_slice_groups_minus1 + 1 - 1).bit_length())
                for i in range(pic_size_in_map_units_minus1 + 1):
                    tb.u(f"slice_group_id[{i}]", bits)

        num_ref_idx_l0_minus1 = tb.ue("num_ref_idx_l0_default_active_minus1")
        num_ref_idx_l1_minus1 = tb.ue("num_ref_idx_l1_default_active_minus1")
        weighted_pred_flag = tb.flag("weighted_pred_flag")
        weighted_bipred_idc = tb.u("weighted_bipred_idc", 2)
        pic_init_qp_minus26 = tb.se("pic_init_qp_minus26")
        pic_init_qs_minus26 = tb.se("pic_init_qs_minus26")
        chroma_qp_index_offset = tb.se("chroma_qp_index_offset")
        deblocking_present = tb.flag("deblocking_filter_control_present_flag")
        constrained_intra = tb.flag("constrained_intra_pred_flag")
        redundant_pic_cnt = tb.flag("redundant_pic_cnt_present_flag")

        # High profile 扩展：存在与否由「还有没有数据」决定，不由标志位决定
        transform_8x8: int | None = None
        pic_scaling_matrix_present: int | None = None
        second_chroma_qp_offset: int | None = None
        if reader.more_rbsp_data():
            transform_8x8 = tb.flag("transform_8x8_mode_flag")
            pic_scaling_matrix_present = tb.flag("pic_scaling_matrix_present_flag")
            if pic_scaling_matrix_present:
                # 8x8 矩阵个数取决于 transform_8x8 与色度格式；
                # 色度格式在 SPS 里，此处按最常见的非 4:4:4 处理。
                # 4:4:4 的准确解析需要 SPS 上下文 —— 见下方 parse_pps_with_sps。
                parse_scaling_matrices(
                    tb, chroma_format_idc=1, count_8x8=2 * transform_8x8
                )
            second_chroma_qp_offset = tb.se("second_chroma_qp_index_offset")

        tb.rbsp_trailing_bits()

    return Pps(
        pic_parameter_set_id=pps_id,
        seq_parameter_set_id=sps_id,
        entropy_coding_mode_flag=entropy_coding_mode_flag,
        bottom_field_pic_order_in_frame_present_flag=bottom_field_flag,
        num_slice_groups=num_slice_groups_minus1 + 1,
        slice_group_map_type=slice_group_map_type,
        num_ref_idx_l0_default_active=num_ref_idx_l0_minus1 + 1,
        num_ref_idx_l1_default_active=num_ref_idx_l1_minus1 + 1,
        weighted_pred_flag=weighted_pred_flag,
        weighted_bipred_idc=weighted_bipred_idc,
        pic_init_qp=pic_init_qp_minus26 + 26,
        pic_init_qs=pic_init_qs_minus26 + 26,
        chroma_qp_index_offset=chroma_qp_index_offset,
        deblocking_filter_control_present_flag=deblocking_present,
        constrained_intra_pred_flag=constrained_intra,
        redundant_pic_cnt_present_flag=redundant_pic_cnt,
        transform_8x8_mode_flag=transform_8x8,
        pic_scaling_matrix_present_flag=pic_scaling_matrix_present,
        second_chroma_qp_index_offset=second_chroma_qp_offset,
        root=tb.root(),
    )
