"""HEVC PPS 解析（§7.3.2.3）。

比 H.264 的 PPS 复杂得多 —— 多了 tile 配置、WPP、依赖 slice、
色度 QP 偏移列表等 HEVC 特有工具的开关。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.hevc.scaling_list import parse_scaling_list_data
from video_analyzer.syntax.tree import TreeBuilder


@dataclass(frozen=True)
class Pps:
    """HEVC PPS 关键字段。"""

    pps_pic_parameter_set_id: int
    pps_seq_parameter_set_id: int
    dependent_slice_segments_enabled_flag: int
    output_flag_present_flag: int
    num_extra_slice_header_bits: int
    sign_data_hiding_enabled_flag: int
    cabac_init_present_flag: int
    num_ref_idx_l0_default_active: int
    num_ref_idx_l1_default_active: int
    init_qp: int
    constrained_intra_pred_flag: int
    transform_skip_enabled_flag: int
    cu_qp_delta_enabled_flag: int
    diff_cu_qp_delta_depth: int
    pps_cb_qp_offset: int
    pps_cr_qp_offset: int
    pps_slice_chroma_qp_offsets_present_flag: int
    weighted_pred_flag: int
    weighted_bipred_flag: int
    transquant_bypass_enabled_flag: int
    tiles_enabled_flag: int
    entropy_coding_sync_enabled_flag: int
    num_tile_columns: int
    num_tile_rows: int
    uniform_spacing_flag: int
    loop_filter_across_tiles_enabled_flag: int
    pps_loop_filter_across_slices_enabled_flag: int
    deblocking_filter_control_present_flag: int
    deblocking_filter_override_enabled_flag: int
    pps_deblocking_filter_disabled_flag: int
    pps_beta_offset_div2: int
    pps_tc_offset_div2: int
    pps_scaling_list_data_present_flag: int
    lists_modification_present_flag: int
    log2_parallel_merge_level: int
    slice_segment_header_extension_present_flag: int
    root: SyntaxNode

    @property
    def wpp_enabled(self) -> bool:
        """波前并行处理（HEVC 特有的并行工具）。"""
        return bool(self.entropy_coding_sync_enabled_flag)

    @property
    def partition_mode_zh(self) -> str:
        """分块方式描述 —— tile / WPP / 单一。"""
        parts = []
        if self.tiles_enabled_flag:
            parts.append(f"Tile {self.num_tile_columns}x{self.num_tile_rows}")
        if self.entropy_coding_sync_enabled_flag:
            parts.append("WPP")
        return " + ".join(parts) if parts else "单一分块"


def parse_pps(rbsp_body: bytes, base_bit_offset: int) -> Pps:
    """解析 PPS RBSP（不含两字节 NAL 头）。"""
    rbsp = extract_rbsp(rbsp_body)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    with tb.structure("pic_parameter_set_rbsp"):
        pps_id = tb.ue("pps_pic_parameter_set_id")
        sps_id = tb.ue("pps_seq_parameter_set_id")
        dependent_slice = tb.flag("dependent_slice_segments_enabled_flag")
        output_flag_present = tb.flag("output_flag_present_flag")
        extra_bits = tb.u("num_extra_slice_header_bits", 3)
        sign_data_hiding = tb.flag("sign_data_hiding_enabled_flag")
        cabac_init_present = tb.flag("cabac_init_present_flag")
        num_l0_minus1 = tb.ue("num_ref_idx_l0_default_active_minus1")
        num_l1_minus1 = tb.ue("num_ref_idx_l1_default_active_minus1")
        init_qp_minus26 = tb.se("init_qp_minus26")
        constrained_intra = tb.flag("constrained_intra_pred_flag")
        transform_skip = tb.flag("transform_skip_enabled_flag")
        cu_qp_delta = tb.flag("cu_qp_delta_enabled_flag")
        diff_cu_qp_depth = 0
        if cu_qp_delta:
            diff_cu_qp_depth = tb.ue("diff_cu_qp_delta_depth")
        cb_offset = tb.se("pps_cb_qp_offset")
        cr_offset = tb.se("pps_cr_qp_offset")
        slice_chroma_qp = tb.flag("pps_slice_chroma_qp_offsets_present_flag")
        weighted_pred = tb.flag("weighted_pred_flag")
        weighted_bipred = tb.flag("weighted_bipred_flag")
        transquant_bypass = tb.flag("transquant_bypass_enabled_flag")
        tiles_enabled = tb.flag("tiles_enabled_flag")
        entropy_sync = tb.flag("entropy_coding_sync_enabled_flag")

        num_tile_cols = num_tile_rows = 1
        uniform_spacing = 1
        loop_filter_across_tiles = 1
        if tiles_enabled:
            num_tile_cols = tb.ue("num_tile_columns_minus1") + 1
            num_tile_rows = tb.ue("num_tile_rows_minus1") + 1
            uniform_spacing = tb.flag("uniform_spacing_flag")
            if not uniform_spacing:
                for i in range(num_tile_cols - 1):
                    tb.ue(f"column_width_minus1[{i}]")
                for i in range(num_tile_rows - 1):
                    tb.ue(f"row_height_minus1[{i}]")
            loop_filter_across_tiles = tb.flag(
                "loop_filter_across_tiles_enabled_flag"
            )

        loop_filter_across_slices = tb.flag(
            "pps_loop_filter_across_slices_enabled_flag"
        )

        deblocking_control = tb.flag("deblocking_filter_control_present_flag")
        deblocking_override = 0
        deblocking_disabled = 0
        beta_offset = tc_offset = 0
        if deblocking_control:
            deblocking_override = tb.flag("deblocking_filter_override_enabled_flag")
            deblocking_disabled = tb.flag("pps_deblocking_filter_disabled_flag")
            if not deblocking_disabled:
                beta_offset = tb.se("pps_beta_offset_div2")
                tc_offset = tb.se("pps_tc_offset_div2")

        scaling_list_present = tb.flag("pps_scaling_list_data_present_flag")
        if scaling_list_present:
            parse_scaling_list_data(tb)

        lists_modification = tb.flag("lists_modification_present_flag")
        log2_parallel_merge = tb.ue("log2_parallel_merge_level_minus2") + 2
        slice_header_ext = tb.flag("slice_segment_header_extension_present_flag")

        if tb.flag("pps_extension_present_flag"):
            for name in (
                "pps_range_extension_flag",
                "pps_multilayer_extension_flag",
                "pps_3d_extension_flag",
                "pps_scc_extension_flag",
            ):
                tb.flag(name)
            tb.u("pps_extension_4bits", 4)

        try:
            tb.rbsp_trailing_bits()
        except Exception:  # noqa: BLE001
            pass

    return Pps(
        pps_pic_parameter_set_id=pps_id,
        pps_seq_parameter_set_id=sps_id,
        dependent_slice_segments_enabled_flag=dependent_slice,
        output_flag_present_flag=output_flag_present,
        num_extra_slice_header_bits=extra_bits,
        sign_data_hiding_enabled_flag=sign_data_hiding,
        cabac_init_present_flag=cabac_init_present,
        num_ref_idx_l0_default_active=num_l0_minus1 + 1,
        num_ref_idx_l1_default_active=num_l1_minus1 + 1,
        init_qp=init_qp_minus26 + 26,
        constrained_intra_pred_flag=constrained_intra,
        transform_skip_enabled_flag=transform_skip,
        cu_qp_delta_enabled_flag=cu_qp_delta,
        diff_cu_qp_delta_depth=diff_cu_qp_depth,
        pps_cb_qp_offset=cb_offset,
        pps_cr_qp_offset=cr_offset,
        pps_slice_chroma_qp_offsets_present_flag=slice_chroma_qp,
        weighted_pred_flag=weighted_pred,
        weighted_bipred_flag=weighted_bipred,
        transquant_bypass_enabled_flag=transquant_bypass,
        tiles_enabled_flag=tiles_enabled,
        entropy_coding_sync_enabled_flag=entropy_sync,
        num_tile_columns=num_tile_cols,
        num_tile_rows=num_tile_rows,
        uniform_spacing_flag=uniform_spacing,
        loop_filter_across_tiles_enabled_flag=loop_filter_across_tiles,
        pps_loop_filter_across_slices_enabled_flag=loop_filter_across_slices,
        deblocking_filter_control_present_flag=deblocking_control,
        deblocking_filter_override_enabled_flag=deblocking_override,
        pps_deblocking_filter_disabled_flag=deblocking_disabled,
        pps_beta_offset_div2=beta_offset,
        pps_tc_offset_div2=tc_offset,
        pps_scaling_list_data_present_flag=scaling_list_present,
        lists_modification_present_flag=lists_modification,
        log2_parallel_merge_level=log2_parallel_merge,
        slice_segment_header_extension_present_flag=slice_header_ext,
        root=tb.root(),
    )
