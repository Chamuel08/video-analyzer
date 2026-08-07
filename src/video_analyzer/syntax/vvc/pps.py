"""VVC PPS 解析（§7.3.2.5）。

元素名与 ffmpeg CBS 对齐 —— SC-401 的前提。

**范围限定**：tile/slice 的矩形划分（`pps_no_pic_partition_flag=0` 时的
那一大段）解结构以推进位置，但不保留明细 —— 划分的可视化属逐块层
（P6/P7），届时数据来自 VTM 而非 PPS。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.tree import TreeBuilder


@dataclass(frozen=True)
class Pps:
    """VVC PPS 的关键字段。"""

    pps_pic_parameter_set_id: int
    pps_seq_parameter_set_id: int
    pps_mixed_nalu_types_in_pic_flag: int
    pps_pic_width_in_luma_samples: int
    pps_pic_height_in_luma_samples: int
    pps_no_pic_partition_flag: int
    pps_cabac_init_present_flag: int
    pps_weighted_pred_flag: int
    pps_weighted_bipred_flag: int
    pps_ref_wraparound_enabled_flag: int
    pps_init_qp_minus26: int
    pps_cu_qp_delta_enabled_flag: int
    pps_chroma_tool_offsets_present_flag: int
    pps_deblocking_filter_control_present_flag: int
    pps_num_tiles: int
    """tile 总数（无划分时为 1）。"""
    pps_num_slices: int
    """slice 总数（无划分时为 1）。"""

    root: SyntaxNode

    @property
    def init_qp(self) -> int:
        return self.pps_init_qp_minus26 + 26

    @property
    def key(self) -> tuple[int, int]:
        """参数集版本管理用的键（对齐 h264/hevc 的 pps_key 约定）。"""
        return (0, self.pps_pic_parameter_set_id + 1)


def parse_pps(payload: bytes, base_bit_offset: int) -> Pps:
    """解析 PPS RBSP（不含 NAL 头）。"""
    rbsp = extract_rbsp(payload)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    with tb.structure("pic_parameter_set_rbsp"):
        pps_id = tb.f("pps_pic_parameter_set_id", 6)
        sps_id = tb.f("pps_seq_parameter_set_id", 4)
        mixed_nalu = tb.flag("pps_mixed_nalu_types_in_pic_flag")
        width = tb.ue("pps_pic_width_in_luma_samples")
        height = tb.ue("pps_pic_height_in_luma_samples")

        if tb.flag("pps_conformance_window_flag"):
            for name in ("left", "right", "top", "bottom"):
                tb.ue(f"pps_conf_win_{name}_offset")

        if tb.flag("pps_scaling_window_explicit_signalling_flag"):
            for name in ("left", "right", "top", "bottom"):
                tb.se(f"pps_scaling_win_{name}_offset")

        tb.flag("pps_output_flag_present_flag")
        no_partition = tb.flag("pps_no_pic_partition_flag")
        subpic_id_map = tb.flag("pps_subpic_id_mapping_present_flag")
        if subpic_id_map:
            raise NotImplementedError(
                "PPS 的子图像 ID 映射尚未解析（多子图像流）"
            )

        num_tiles = num_slices = 1
        if not no_partition:
            num_tiles, num_slices = _parse_pic_partition(tb)

        cabac_init = tb.flag("pps_cabac_init_present_flag")
        for i in range(2):
            tb.ue(f"pps_num_ref_idx_default_active_minus1[{i}]")
        tb.flag("pps_rpl1_idx_present_flag")

        weighted_pred = tb.flag("pps_weighted_pred_flag")
        weighted_bipred = tb.flag("pps_weighted_bipred_flag")
        ref_wraparound = tb.flag("pps_ref_wraparound_enabled_flag")
        if ref_wraparound:
            tb.ue("pps_pic_width_minus_wraparound_offset")

        init_qp = tb.se("pps_init_qp_minus26")
        cu_qp_delta = tb.flag("pps_cu_qp_delta_enabled_flag")
        chroma_offsets = tb.flag("pps_chroma_tool_offsets_present_flag")
        if chroma_offsets:
            _parse_chroma_tool_offsets(tb)

        deblock_control = tb.flag("pps_deblocking_filter_control_present_flag")
        if deblock_control:
            _parse_deblocking(tb, chroma_offsets)

        tb.flag("pps_picture_header_extension_present_flag")
        tb.flag("pps_slice_header_extension_present_flag")
        tb.flag("pps_extension_flag")
        tb.rbsp_trailing_bits()

    return Pps(
        pps_pic_parameter_set_id=pps_id,
        pps_seq_parameter_set_id=sps_id,
        pps_mixed_nalu_types_in_pic_flag=mixed_nalu,
        pps_pic_width_in_luma_samples=width,
        pps_pic_height_in_luma_samples=height,
        pps_no_pic_partition_flag=no_partition,
        pps_cabac_init_present_flag=cabac_init,
        pps_weighted_pred_flag=weighted_pred,
        pps_weighted_bipred_flag=weighted_bipred,
        pps_ref_wraparound_enabled_flag=ref_wraparound,
        pps_init_qp_minus26=init_qp,
        pps_cu_qp_delta_enabled_flag=cu_qp_delta,
        pps_chroma_tool_offsets_present_flag=chroma_offsets,
        pps_deblocking_filter_control_present_flag=deblock_control,
        pps_num_tiles=num_tiles,
        pps_num_slices=num_slices,
        root=tb.root(),
    )


def _parse_pic_partition(tb: TreeBuilder) -> tuple[int, int]:
    """tile/slice 划分（§7.3.2.5）。返回 (tile 数, slice 数)。

    只算出数量，不保留每个 tile/slice 的坐标 ——
    划分的可视化数据由逐块层（VTM）提供，此处只需知道规模。
    """
    tb.f("pps_log2_ctu_size_minus5", 2)
    num_cols = tb.ue("pps_num_exp_tile_columns_minus1") + 1
    num_rows = tb.ue("pps_num_exp_tile_rows_minus1") + 1
    for i in range(num_cols):
        tb.ue(f"pps_tile_column_width_minus1[{i}]")
    for i in range(num_rows):
        tb.ue(f"pps_tile_row_height_minus1[{i}]")

    num_tiles = num_cols * num_rows
    num_slices = num_tiles
    if num_tiles > 1:
        tb.flag("pps_loop_filter_across_tiles_enabled_flag")
        rect_slice = tb.flag("pps_rect_slice_flag")
        if rect_slice:
            single_slice_per_subpic = tb.flag(
                "pps_single_slice_per_subpic_flag"
            )
            if not single_slice_per_subpic:
                # 逐 slice 的坐标字段宽度依赖 tile 网格，成本高收益低。
                # 如实报未支持而非猜（章程 I.1）。
                raise NotImplementedError(
                    "PPS 的矩形 slice 明细划分尚未解析"
                )
        tb.flag("pps_loop_filter_across_slices_enabled_flag")
    return num_tiles, num_slices


def _parse_chroma_tool_offsets(tb: TreeBuilder) -> None:
    """色度工具偏移（§7.3.2.5）。"""
    tb.se("pps_cb_qp_offset")
    tb.se("pps_cr_qp_offset")
    joint_cbcr_present = tb.flag("pps_joint_cbcr_qp_offset_present_flag")
    if joint_cbcr_present:
        tb.se("pps_joint_cbcr_qp_offset_value")
    tb.flag("pps_slice_chroma_qp_offsets_present_flag")
    if tb.flag("pps_cu_chroma_qp_offset_list_enabled_flag"):
        n = tb.ue("pps_chroma_qp_offset_list_len_minus1") + 1
        for i in range(n):
            tb.se(f"pps_cb_qp_offset_list[{i}]")
            tb.se(f"pps_cr_qp_offset_list[{i}]")
            # 复用外层已读的标志 —— 该字段在列表内不重复出现（§7.3.2.5）
            if joint_cbcr_present:
                tb.se(f"pps_joint_cbcr_qp_offset_list[{i}]")


def _parse_deblocking(tb: TreeBuilder, chroma_offsets: int) -> None:
    """去块滤波参数（§7.3.2.5）。"""
    tb.flag("pps_deblocking_filter_override_enabled_flag")
    if not tb.flag("pps_deblocking_filter_disabled_flag"):
        tb.flag("pps_dbf_info_in_ph_flag")
        tb.se("pps_luma_beta_offset_div2")
        tb.se("pps_luma_tc_offset_div2")
        if chroma_offsets:
            for comp in ("cb", "cr"):
                tb.se(f"pps_{comp}_beta_offset_div2")
                tb.se(f"pps_{comp}_tc_offset_div2")
