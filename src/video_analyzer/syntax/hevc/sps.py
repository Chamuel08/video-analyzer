"""HEVC SPS 解析（§7.3.2.2）。

元素名与 ffmpeg CBS 对齐 —— SC-201（与 trace_headers 零差异）的前提。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.hevc.ptl import parse_profile_tier_level, profile_name
from video_analyzer.syntax.hevc.st_rps import parse_short_term_ref_pic_set
from video_analyzer.syntax.hevc.scaling_list import parse_scaling_list_data
from video_analyzer.syntax.hevc.vui import parse_vui
from video_analyzer.syntax.tree import TreeBuilder

CHROMA_FORMAT_NAMES: dict[int, str] = {
    0: "单色 (4:0:0)",
    1: "4:2:0",
    2: "4:2:2",
    3: "4:4:4",
}


@dataclass(frozen=True)
class Sps:
    """HEVC SPS 的关键字段。"""

    sps_seq_parameter_set_id: int
    sps_video_parameter_set_id: int
    sps_max_sub_layers: int
    general_profile_idc: int
    general_tier_flag: int
    general_level_idc: int
    chroma_format_idc: int
    separate_colour_plane_flag: int
    pic_width_in_luma_samples: int
    pic_height_in_luma_samples: int
    bit_depth_luma: int
    bit_depth_chroma: int
    log2_max_pic_order_cnt_lsb: int
    log2_min_luma_coding_block_size: int
    log2_diff_max_min_luma_coding_block_size: int
    log2_min_luma_transform_block_size: int
    log2_diff_max_min_luma_transform_block_size: int
    max_transform_hierarchy_depth_inter: int
    max_transform_hierarchy_depth_intra: int
    scaling_list_enabled_flag: int
    amp_enabled_flag: int
    sample_adaptive_offset_enabled_flag: int
    pcm_enabled_flag: int
    num_short_term_ref_pic_sets: int
    long_term_ref_pics_present_flag: int
    sps_temporal_mvp_enabled_flag: int
    strong_intra_smoothing_enabled_flag: int
    vui_parameters_present_flag: int
    root: SyntaxNode

    # ------------------------------------------------------ 推导量

    @property
    def width(self) -> int:
        return self.pic_width_in_luma_samples

    @property
    def height(self) -> int:
        return self.pic_height_in_luma_samples

    @property
    def ctb_size(self) -> int:
        """CTB 边长（HEVC 的 CTU 尺寸）—— 16/32/64。

        CtbLog2SizeY = log2_min_luma_coding_block_size
                       + log2_diff_max_min_luma_coding_block_size
        """
        return 1 << (
            self.log2_min_luma_coding_block_size
            + self.log2_diff_max_min_luma_coding_block_size
        )

    @property
    def min_cb_size(self) -> int:
        return 1 << self.log2_min_luma_coding_block_size

    @property
    def ctb_width(self) -> int:
        size = self.ctb_size
        return (self.width + size - 1) // size

    @property
    def ctb_height(self) -> int:
        size = self.ctb_size
        return (self.height + size - 1) // size

    @property
    def profile_name(self) -> str:
        return profile_name(self.general_profile_idc)

    @property
    def tier_name(self) -> str:
        return "High" if self.general_tier_flag else "Main"

    @property
    def level_display(self) -> str:
        """general_level_idc 是 level×30，如 120 → "4.0"。"""
        level = self.general_level_idc / 30.0
        return f"{level:.1f}"

    @property
    def chroma_format_name(self) -> str:
        return CHROMA_FORMAT_NAMES.get(self.chroma_format_idc, "未知")


def parse_sps(rbsp_body: bytes, base_bit_offset: int) -> Sps:
    """解析 SPS RBSP（不含两字节 NAL 头）。"""
    rbsp = extract_rbsp(rbsp_body)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    with tb.structure("seq_parameter_set_rbsp"):
        vps_id = tb.u("sps_video_parameter_set_id", 4)
        max_sub_layers_minus1 = tb.u("sps_max_sub_layers_minus1", 3)
        tb.flag("sps_temporal_id_nesting_flag")

        _space, tier, profile_idc = parse_profile_tier_level(
            tb, max_sub_layers_minus1=max_sub_layers_minus1
        )
        level_idc = tb.root().get_int("general_level_idc") or 0

        sps_id = tb.ue("sps_seq_parameter_set_id")
        chroma_format_idc = tb.ue("chroma_format_idc")
        separate_colour_plane = 0
        if chroma_format_idc == 3:
            separate_colour_plane = tb.flag("separate_colour_plane_flag")

        width = tb.ue("pic_width_in_luma_samples")
        height = tb.ue("pic_height_in_luma_samples")

        if tb.flag("conformance_window_flag"):
            tb.ue("conf_win_left_offset")
            tb.ue("conf_win_right_offset")
            tb.ue("conf_win_top_offset")
            tb.ue("conf_win_bottom_offset")

        bit_depth_luma_minus8 = tb.ue("bit_depth_luma_minus8")
        bit_depth_chroma_minus8 = tb.ue("bit_depth_chroma_minus8")
        log2_max_poc_lsb_minus4 = tb.ue("log2_max_pic_order_cnt_lsb_minus4")

        sub_layer_ordering = tb.flag("sps_sub_layer_ordering_info_present_flag")
        start = 0 if sub_layer_ordering else max_sub_layers_minus1
        for i in range(start, max_sub_layers_minus1 + 1):
            tb.ue(f"sps_max_dec_pic_buffering_minus1[{i}]")
            tb.ue(f"sps_max_num_reorder_pics[{i}]")
            tb.ue(f"sps_max_latency_increase_plus1[{i}]")

        log2_min_cb_minus3 = tb.ue("log2_min_luma_coding_block_size_minus3")
        log2_diff_cb = tb.ue("log2_diff_max_min_luma_coding_block_size")
        log2_min_tb_minus2 = tb.ue("log2_min_luma_transform_block_size_minus2")
        log2_diff_tb = tb.ue("log2_diff_max_min_luma_transform_block_size")
        max_depth_inter = tb.ue("max_transform_hierarchy_depth_inter")
        max_depth_intra = tb.ue("max_transform_hierarchy_depth_intra")

        scaling_list_enabled = tb.flag("scaling_list_enabled_flag")
        if scaling_list_enabled:
            if tb.flag("sps_scaling_list_data_present_flag"):
                parse_scaling_list_data(tb)

        amp_enabled = tb.flag("amp_enabled_flag")
        sao_enabled = tb.flag("sample_adaptive_offset_enabled_flag")

        pcm_enabled = tb.flag("pcm_enabled_flag")
        if pcm_enabled:
            tb.u("pcm_sample_bit_depth_luma_minus1", 4)
            tb.u("pcm_sample_bit_depth_chroma_minus1", 4)
            tb.ue("log2_min_pcm_luma_coding_block_size_minus3")
            tb.ue("log2_diff_max_min_pcm_luma_coding_block_size")
            tb.flag("pcm_loop_filter_disabled_flag")

        num_st_rps = tb.ue("num_short_term_ref_pic_sets")
        for i in range(num_st_rps):
            parse_short_term_ref_pic_set(tb, i, num_st_rps)

        long_term_present = tb.flag("long_term_ref_pics_present_flag")
        if long_term_present:
            num_lt = tb.ue("num_long_term_ref_pics_sps")
            for i in range(num_lt):
                tb.u(f"lt_ref_pic_poc_lsb_sps[{i}]", log2_max_poc_lsb_minus4 + 4)
                tb.flag(f"used_by_curr_pic_lt_sps_flag[{i}]")

        temporal_mvp = tb.flag("sps_temporal_mvp_enabled_flag")
        strong_intra = tb.flag("strong_intra_smoothing_enabled_flag")

        vui_present = tb.flag("vui_parameters_present_flag")
        if vui_present:
            parse_vui(tb, max_sub_layers_minus1=max_sub_layers_minus1)

        if tb.flag("sps_extension_present_flag"):
            # 扩展标志位；具体扩展语法量大且对 v0.2 价值低，
            # 读完标志后按 more_rbsp_data 消费剩余（不猜内容）
            for name in (
                "sps_range_extension_flag",
                "sps_multilayer_extension_flag",
                "sps_3d_extension_flag",
                "sps_scc_extension_flag",
            ):
                tb.flag(name)
            tb.u("sps_extension_4bits", 4)

        try:
            tb.rbsp_trailing_bits()
        except Exception:  # noqa: BLE001 — 扩展未解析完时尾部可能对不上
            pass

        tb.note("CtbSizeY", 1 << (log2_min_cb_minus3 + 3 + log2_diff_cb))
        tb.note("PicWidthInCtbsY", -(-width // (1 << (log2_min_cb_minus3 + 3 + log2_diff_cb))))

    return Sps(
        sps_seq_parameter_set_id=sps_id,
        sps_video_parameter_set_id=vps_id,
        sps_max_sub_layers=max_sub_layers_minus1 + 1,
        general_profile_idc=profile_idc,
        general_tier_flag=tier,
        general_level_idc=level_idc,
        chroma_format_idc=chroma_format_idc,
        separate_colour_plane_flag=separate_colour_plane,
        pic_width_in_luma_samples=width,
        pic_height_in_luma_samples=height,
        bit_depth_luma=bit_depth_luma_minus8 + 8,
        bit_depth_chroma=bit_depth_chroma_minus8 + 8,
        log2_max_pic_order_cnt_lsb=log2_max_poc_lsb_minus4 + 4,
        log2_min_luma_coding_block_size=log2_min_cb_minus3 + 3,
        log2_diff_max_min_luma_coding_block_size=log2_diff_cb,
        log2_min_luma_transform_block_size=log2_min_tb_minus2 + 2,
        log2_diff_max_min_luma_transform_block_size=log2_diff_tb,
        max_transform_hierarchy_depth_inter=max_depth_inter,
        max_transform_hierarchy_depth_intra=max_depth_intra,
        scaling_list_enabled_flag=scaling_list_enabled,
        amp_enabled_flag=amp_enabled,
        sample_adaptive_offset_enabled_flag=sao_enabled,
        pcm_enabled_flag=pcm_enabled,
        num_short_term_ref_pic_sets=num_st_rps,
        long_term_ref_pics_present_flag=long_term_present,
        sps_temporal_mvp_enabled_flag=temporal_mvp,
        strong_intra_smoothing_enabled_flag=strong_intra,
        vui_parameters_present_flag=vui_present,
        root=tb.root(),
    )
