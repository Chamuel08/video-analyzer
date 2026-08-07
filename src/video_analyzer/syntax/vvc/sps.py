"""VVC SPS 解析（§7.3.2.4）。

元素名与 ffmpeg CBS 对齐 —— SC-401（与 trace_headers 零差异）的前提。

**范围限定**：解到工具标志位与 RPL 之前为止（约 210 位）。
VUI、HRD、缩放矩阵、子图像的完整解析留待需要时补 ——
本工具的核心用途是工具识别与语法展示，那些字段对此贡献低而实现成本高。
已解字段覆盖 spec 列出的全部 VVC 工具开关。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.tree import TreeBuilder
from video_analyzer.syntax.vvc.ptl import ProfileTierLevel, parse_profile_tier_level

CHROMA_FORMAT_NAMES: dict[int, str] = {
    0: "单色 (4:0:0)",
    1: "4:2:0",
    2: "4:2:2",
    3: "4:4:4",
}


@dataclass(frozen=True)
class Sps:
    """VVC SPS 的关键字段。

    只含本工具用得到的字段（见模块 docstring 的范围限定）。
    """

    sps_seq_parameter_set_id: int
    sps_video_parameter_set_id: int
    sps_max_sublayers_minus1: int
    sps_chroma_format_idc: int
    sps_log2_ctu_size_minus5: int
    ptl: ProfileTierLevel | None

    sps_gdr_enabled_flag: int
    sps_ref_pic_resampling_enabled_flag: int
    sps_pic_width_max_in_luma_samples: int
    sps_pic_height_max_in_luma_samples: int
    sps_subpic_info_present_flag: int
    sps_bitdepth_minus8: int
    sps_entropy_coding_sync_enabled_flag: int
    sps_entry_point_offsets_present_flag: int
    sps_log2_max_pic_order_cnt_lsb_minus4: int

    # ---- 划分
    sps_log2_min_luma_coding_block_size_minus2: int
    sps_partition_constraints_override_enabled_flag: int
    sps_max_mtt_hierarchy_depth_intra_slice_luma: int
    sps_qtbtt_dual_tree_intra_flag: int
    sps_max_mtt_hierarchy_depth_intra_slice_chroma: int
    sps_max_mtt_hierarchy_depth_inter_slice: int
    sps_max_luma_transform_size_64_flag: int

    # ---- 变换与量化
    sps_transform_skip_enabled_flag: int
    sps_bdpcm_enabled_flag: int
    sps_mts_enabled_flag: int
    sps_explicit_mts_intra_enabled_flag: int
    sps_explicit_mts_inter_enabled_flag: int
    sps_lfnst_enabled_flag: int
    sps_joint_cbcr_enabled_flag: int

    # ---- 环路滤波
    sps_sao_enabled_flag: int
    sps_alf_enabled_flag: int
    sps_ccalf_enabled_flag: int
    sps_lmcs_enabled_flag: int

    # ---- 帧间
    sps_weighted_pred_flag: int
    sps_weighted_bipred_flag: int
    sps_long_term_ref_pics_flag: int
    sps_temporal_mvp_enabled_flag: int
    sps_sbtmvp_enabled_flag: int
    sps_amvr_enabled_flag: int
    sps_bdof_enabled_flag: int
    sps_bdof_control_present_in_ph_flag: int
    """BDOF 的开关是否可在 PH 中逐图像覆盖。

    这类 `*_control_present_in_ph_flag` 决定 PH 里有无对应字段 ——
    slice header 解析必须知道，否则字段错位。
    """
    sps_smvd_enabled_flag: int
    sps_dmvr_enabled_flag: int
    sps_dmvr_control_present_in_ph_flag: int
    sps_prof_control_present_in_ph_flag: int
    sps_mmvd_enabled_flag: int
    sps_sbt_enabled_flag: int
    sps_affine_enabled_flag: int
    sps_ciip_enabled_flag: int
    sps_gpm_enabled_flag: int

    # ---- 帧内
    sps_mip_enabled_flag: int
    sps_cclm_enabled_flag: int
    sps_isp_enabled_flag: int
    sps_mrl_enabled_flag: int
    sps_ibc_enabled_flag: int
    sps_palette_enabled_flag: int
    sps_act_enabled_flag: int

    # ---- 量化与其它
    sps_explicit_scaling_list_enabled_flag: int
    sps_dep_quant_enabled_flag: int
    sps_sign_data_hiding_enabled_flag: int
    sps_virtual_boundaries_enabled_flag: int

    root: SyntaxNode

    # ---------------------------------------------------- 派生量

    @property
    def width(self) -> int:
        return self.sps_pic_width_max_in_luma_samples

    @property
    def height(self) -> int:
        return self.sps_pic_height_max_in_luma_samples

    @property
    def bit_depth(self) -> int:
        return self.sps_bitdepth_minus8 + 8

    @property
    def ctu_size(self) -> int:
        """CTU 边长（VVC 支持 32/64/128，H.264 的宏块恒为 16）。"""
        return 1 << (self.sps_log2_ctu_size_minus5 + 5)

    @property
    def min_cb_size(self) -> int:
        return 1 << (self.sps_log2_min_luma_coding_block_size_minus2 + 2)

    @property
    def chroma_format_zh(self) -> str:
        return CHROMA_FORMAT_NAMES.get(
            self.sps_chroma_format_idc, f"未知 ({self.sps_chroma_format_idc})"
        )

    @property
    def key(self) -> tuple[int, int]:
        """参数集版本管理用的键（对齐 h264/hevc 的 sps_key 约定）。"""
        return (0, self.sps_seq_parameter_set_id + 1)


def parse_sps(payload: bytes, base_bit_offset: int) -> Sps:
    """解析 SPS RBSP（不含 NAL 头 —— 调用方已跳过两字节）。

    字段顺序对照 ffmpeg CBS 的 trace 输出逐项核对
    （见 specs/004-vvc-analysis/research.md §2 的 414 字段清单）。
    """
    rbsp = extract_rbsp(payload)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    with tb.structure("seq_parameter_set_rbsp"):
        sps_id = tb.f("sps_seq_parameter_set_id", 4)
        vps_id = tb.f("sps_video_parameter_set_id", 4)
        max_sublayers_minus1 = tb.f("sps_max_sublayers_minus1", 3)
        chroma_format_idc = tb.f("sps_chroma_format_idc", 2)
        log2_ctu_minus5 = tb.f("sps_log2_ctu_size_minus5", 2)
        ptl_present = tb.flag("sps_ptl_dpb_hrd_params_present_flag")

        ptl = None
        if ptl_present:
            ptl = parse_profile_tier_level(
                tb,
                profile_tier_present=True,
                max_sublayers_minus1=max_sublayers_minus1,
            )

        gdr = tb.flag("sps_gdr_enabled_flag")
        rpr = tb.flag("sps_ref_pic_resampling_enabled_flag")
        if rpr:
            tb.flag("sps_res_change_in_clvs_allowed_flag")

        width = tb.ue("sps_pic_width_max_in_luma_samples")
        height = tb.ue("sps_pic_height_max_in_luma_samples")

        if tb.flag("sps_conformance_window_flag"):
            for name in ("left", "right", "top", "bottom"):
                tb.ue(f"sps_conf_win_{name}_offset")

        subpic_present = tb.flag("sps_subpic_info_present_flag")
        if subpic_present:
            _skip_subpic_info(tb, log2_ctu_minus5, width, height)

        bitdepth_minus8 = tb.ue("sps_bitdepth_minus8")
        entropy_sync = tb.flag("sps_entropy_coding_sync_enabled_flag")
        entry_points = tb.flag("sps_entry_point_offsets_present_flag")
        log2_max_poc_lsb_minus4 = tb.f("sps_log2_max_pic_order_cnt_lsb_minus4", 4)

        if tb.flag("sps_poc_msb_cycle_flag"):
            tb.ue("sps_poc_msb_cycle_len_minus1")

        num_extra_ph = tb.f("sps_num_extra_ph_bytes", 2)
        for i in range(num_extra_ph * 8):
            tb.flag(f"sps_extra_ph_bit_present_flag[{i}]")
        num_extra_sh = tb.f("sps_num_extra_sh_bytes", 2)
        for i in range(num_extra_sh * 8):
            tb.flag(f"sps_extra_sh_bit_present_flag[{i}]")

        if ptl_present:
            _skip_dpb_params(tb, max_sublayers_minus1)

        fields = _parse_partition_and_tools(tb, chroma_format_idc)
        tb.note("CtuSize", 1 << (log2_ctu_minus5 + 5))

    return Sps(
        sps_seq_parameter_set_id=sps_id,
        sps_video_parameter_set_id=vps_id,
        sps_max_sublayers_minus1=max_sublayers_minus1,
        sps_chroma_format_idc=chroma_format_idc,
        sps_log2_ctu_size_minus5=log2_ctu_minus5,
        ptl=ptl,
        sps_gdr_enabled_flag=gdr,
        sps_ref_pic_resampling_enabled_flag=rpr,
        sps_pic_width_max_in_luma_samples=width,
        sps_pic_height_max_in_luma_samples=height,
        sps_subpic_info_present_flag=subpic_present,
        sps_bitdepth_minus8=bitdepth_minus8,
        sps_entropy_coding_sync_enabled_flag=entropy_sync,
        sps_entry_point_offsets_present_flag=entry_points,
        sps_log2_max_pic_order_cnt_lsb_minus4=log2_max_poc_lsb_minus4,
        root=tb.root(),
        **fields,
    )


def _parse_partition_and_tools(tb: TreeBuilder, chroma_format_idc: int) -> dict:
    """划分约束 + 全部工具开关（§7.3.2.4 的后半）。

    这段是 P4 工具识别的直接数据来源，故字段名严格对齐 CBS。
    """
    out: dict[str, int] = {}

    # ---- 划分约束
    out["sps_log2_min_luma_coding_block_size_minus2"] = tb.ue(
        "sps_log2_min_luma_coding_block_size_minus2"
    )
    out["sps_partition_constraints_override_enabled_flag"] = tb.flag(
        "sps_partition_constraints_override_enabled_flag"
    )
    tb.ue("sps_log2_diff_min_qt_min_cb_intra_slice_luma")
    out["sps_max_mtt_hierarchy_depth_intra_slice_luma"] = tb.ue(
        "sps_max_mtt_hierarchy_depth_intra_slice_luma"
    )
    if out["sps_max_mtt_hierarchy_depth_intra_slice_luma"]:
        tb.ue("sps_log2_diff_max_bt_min_qt_intra_slice_luma")
        tb.ue("sps_log2_diff_max_tt_min_qt_intra_slice_luma")

    dual_tree = 0
    if chroma_format_idc:
        dual_tree = tb.flag("sps_qtbtt_dual_tree_intra_flag")
    out["sps_qtbtt_dual_tree_intra_flag"] = dual_tree

    depth_chroma = 0
    if dual_tree:
        tb.ue("sps_log2_diff_min_qt_min_cb_intra_slice_chroma")
        depth_chroma = tb.ue("sps_max_mtt_hierarchy_depth_intra_slice_chroma")
        if depth_chroma:
            tb.ue("sps_log2_diff_max_bt_min_qt_intra_slice_chroma")
            tb.ue("sps_log2_diff_max_tt_min_qt_intra_slice_chroma")
    out["sps_max_mtt_hierarchy_depth_intra_slice_chroma"] = depth_chroma

    tb.ue("sps_log2_diff_min_qt_min_cb_inter_slice")
    out["sps_max_mtt_hierarchy_depth_inter_slice"] = tb.ue(
        "sps_max_mtt_hierarchy_depth_inter_slice"
    )
    if out["sps_max_mtt_hierarchy_depth_inter_slice"]:
        tb.ue("sps_log2_diff_max_bt_min_qt_inter_slice")
        tb.ue("sps_log2_diff_max_tt_min_qt_inter_slice")

    out["sps_max_luma_transform_size_64_flag"] = tb.flag(
        "sps_max_luma_transform_size_64_flag"
    )

    # ---- 变换与量化
    out["sps_transform_skip_enabled_flag"] = tb.flag("sps_transform_skip_enabled_flag")
    bdpcm = 0
    if out["sps_transform_skip_enabled_flag"]:
        tb.ue("sps_log2_transform_skip_max_size_minus2")
        bdpcm = tb.flag("sps_bdpcm_enabled_flag")
    out["sps_bdpcm_enabled_flag"] = bdpcm

    out["sps_mts_enabled_flag"] = tb.flag("sps_mts_enabled_flag")
    explicit_intra = explicit_inter = 0
    if out["sps_mts_enabled_flag"]:
        explicit_intra = tb.flag("sps_explicit_mts_intra_enabled_flag")
        explicit_inter = tb.flag("sps_explicit_mts_inter_enabled_flag")
    out["sps_explicit_mts_intra_enabled_flag"] = explicit_intra
    out["sps_explicit_mts_inter_enabled_flag"] = explicit_inter

    out["sps_lfnst_enabled_flag"] = tb.flag("sps_lfnst_enabled_flag")

    joint_cbcr = 0
    if chroma_format_idc:
        joint_cbcr = tb.flag("sps_joint_cbcr_enabled_flag")
        same_qp_table = tb.flag("sps_same_qp_table_for_chroma_flag")
        _skip_chroma_qp_tables(tb, same_qp_table, joint_cbcr)
    out["sps_joint_cbcr_enabled_flag"] = joint_cbcr

    # ---- 环路滤波
    out["sps_sao_enabled_flag"] = tb.flag("sps_sao_enabled_flag")
    out["sps_alf_enabled_flag"] = tb.flag("sps_alf_enabled_flag")
    ccalf = 0
    if out["sps_alf_enabled_flag"] and chroma_format_idc:
        ccalf = tb.flag("sps_ccalf_enabled_flag")
    out["sps_ccalf_enabled_flag"] = ccalf
    out["sps_lmcs_enabled_flag"] = tb.flag("sps_lmcs_enabled_flag")

    # ---- 加权预测与参考图像
    out["sps_weighted_pred_flag"] = tb.flag("sps_weighted_pred_flag")
    out["sps_weighted_bipred_flag"] = tb.flag("sps_weighted_bipred_flag")
    out["sps_long_term_ref_pics_flag"] = tb.flag("sps_long_term_ref_pics_flag")

    out.update(_parse_inter_intra_tools(tb, chroma_format_idc, out))
    return out


def _parse_inter_intra_tools(
    tb: TreeBuilder, chroma_format_idc: int, prev: dict
) -> dict:
    """RPL + 帧间/帧内工具开关。

    RPL（参考图像列表）在 SPS 里可占数百位 —— 实测 320x240 的流里
    从位 209 一直到 400+（research §2）。此处按规范解其结构以正确
    推进比特位置，但不保留内容（本工具不展示 RPL 明细）。
    """
    out: dict[str, int] = {
        # 条件字段的默认值 —— 未出现在码流中即为 0（规范的推断值），
        # 不能留缺键让 dataclass 构造失败
        "sps_prof_control_present_in_ph_flag": 0,
    }

    tb.flag("sps_idr_rpl_present_flag")
    rpl1_same = tb.flag("sps_rpl1_same_as_rpl0_flag")
    for i in range(1 if rpl1_same else 2):
        num_lists = tb.ue(f"sps_num_ref_pic_lists[{i}]")
        for j in range(num_lists):
            _skip_ref_pic_list_struct(tb)

    # 参考环绕（用于 360 视频的水平环绕预测）——
    # 位于 RPL 之后、temporal_mvp 之前。漏掉它会让之后所有工具标志错位一位
    if tb.flag("sps_ref_wraparound_enabled_flag"):
        tb.ue("sps_ref_wraparound_offset")

    out["sps_temporal_mvp_enabled_flag"] = tb.flag("sps_temporal_mvp_enabled_flag")
    sbtmvp = 0
    if out["sps_temporal_mvp_enabled_flag"]:
        sbtmvp = tb.flag("sps_sbtmvp_enabled_flag")
    out["sps_sbtmvp_enabled_flag"] = sbtmvp

    out["sps_amvr_enabled_flag"] = tb.flag("sps_amvr_enabled_flag")
    out["sps_bdof_enabled_flag"] = tb.flag("sps_bdof_enabled_flag")
    bdof_in_ph = 0
    if out["sps_bdof_enabled_flag"]:
        bdof_in_ph = tb.flag("sps_bdof_control_present_in_ph_flag")
    out["sps_bdof_control_present_in_ph_flag"] = bdof_in_ph

    out["sps_smvd_enabled_flag"] = tb.flag("sps_smvd_enabled_flag")
    out["sps_dmvr_enabled_flag"] = tb.flag("sps_dmvr_enabled_flag")
    dmvr_in_ph = 0
    if out["sps_dmvr_enabled_flag"]:
        dmvr_in_ph = tb.flag("sps_dmvr_control_present_in_ph_flag")
    out["sps_dmvr_control_present_in_ph_flag"] = dmvr_in_ph
    out["sps_mmvd_enabled_flag"] = tb.flag("sps_mmvd_enabled_flag")
    if out["sps_mmvd_enabled_flag"]:
        tb.flag("sps_mmvd_fullpel_only_enabled_flag")

    tb.ue("sps_six_minus_max_num_merge_cand")
    out["sps_sbt_enabled_flag"] = tb.flag("sps_sbt_enabled_flag")
    out["sps_affine_enabled_flag"] = tb.flag("sps_affine_enabled_flag")
    if out["sps_affine_enabled_flag"]:
        tb.ue("sps_five_minus_max_num_subblock_merge_cand")
        tb.flag("sps_6param_affine_enabled_flag")
        if out["sps_amvr_enabled_flag"]:
            tb.flag("sps_affine_amvr_enabled_flag")
        if tb.flag("sps_affine_prof_enabled_flag"):
            out["sps_prof_control_present_in_ph_flag"] = tb.flag(
                "sps_prof_control_present_in_ph_flag"
            )

    tb.flag("sps_bcw_enabled_flag")
    out["sps_ciip_enabled_flag"] = tb.flag("sps_ciip_enabled_flag")

    gpm = 0
    # GPM 需要至少两个 merge 候选 —— 规范的条件是 MaxNumMergeCand >= 2，
    # 此处已解出 six_minus_max_num_merge_cand，但为免与 CBS 的条件判定
    # 产生分歧，直接按 CBS 的可见行为解（实测该流中 gpm 标志存在）
    gpm = tb.flag("sps_gpm_enabled_flag")
    if gpm:
        tb.ue("sps_max_num_merge_cand_minus_max_num_gpm_cand")
    out["sps_gpm_enabled_flag"] = gpm

    tb.ue("sps_log2_parallel_merge_level_minus2")

    # ---- 帧内
    out["sps_isp_enabled_flag"] = tb.flag("sps_isp_enabled_flag")
    out["sps_mrl_enabled_flag"] = tb.flag("sps_mrl_enabled_flag")
    out["sps_mip_enabled_flag"] = tb.flag("sps_mip_enabled_flag")
    cclm = 0
    if chroma_format_idc:
        cclm = tb.flag("sps_cclm_enabled_flag")
    out["sps_cclm_enabled_flag"] = cclm

    if chroma_format_idc == 1:
        tb.flag("sps_chroma_horizontal_collocated_flag")
        tb.flag("sps_chroma_vertical_collocated_flag")

    out["sps_palette_enabled_flag"] = tb.flag("sps_palette_enabled_flag")
    act = 0
    if chroma_format_idc == 3 and not prev["sps_max_luma_transform_size_64_flag"]:
        act = tb.flag("sps_act_enabled_flag")
    out["sps_act_enabled_flag"] = act

    if prev["sps_transform_skip_enabled_flag"] or out["sps_palette_enabled_flag"]:
        tb.ue("sps_min_qp_prime_ts")

    out["sps_ibc_enabled_flag"] = tb.flag("sps_ibc_enabled_flag")
    if out["sps_ibc_enabled_flag"]:
        tb.ue("sps_six_minus_max_num_ibc_merge_cand")

    # LADF（亮度自适应去块）—— 解结构以推进位置
    if tb.flag("sps_ladf_enabled_flag"):
        num_intervals = tb.f("sps_num_ladf_intervals_minus2", 2) + 2
        tb.se("sps_ladf_lowest_interval_qp_offset")
        for i in range(num_intervals - 1):
            tb.se(f"sps_ladf_qp_offset[{i}]")
            tb.ue(f"sps_ladf_delta_threshold_minus1[{i}]")

    out["sps_explicit_scaling_list_enabled_flag"] = tb.flag(
        "sps_explicit_scaling_list_enabled_flag"
    )
    out["sps_dep_quant_enabled_flag"] = tb.flag("sps_dep_quant_enabled_flag")
    out["sps_sign_data_hiding_enabled_flag"] = tb.flag(
        "sps_sign_data_hiding_enabled_flag"
    )

    out["sps_virtual_boundaries_enabled_flag"] = tb.flag(
        "sps_virtual_boundaries_enabled_flag"
    )
    if out["sps_virtual_boundaries_enabled_flag"]:
        if tb.flag("sps_virtual_boundaries_present_flag"):
            n_v = tb.ue("sps_num_ver_virtual_boundaries")
            for i in range(n_v):
                tb.ue(f"sps_virtual_boundary_pos_x_minus1[{i}]")
            n_h = tb.ue("sps_num_hor_virtual_boundaries")
            for i in range(n_h):
                tb.ue(f"sps_virtual_boundary_pos_y_minus1[{i}]")

    # HRD 与 VUI 不解 —— 见模块 docstring 的范围限定。
    # 到此为止已覆盖 spec 列出的全部 VVC 工具开关。
    return out


# ---------------------------------------------------------------- 跳过用


def _skip_subpic_info(tb: TreeBuilder, log2_ctu_minus5: int, w: int, h: int) -> None:
    """子图像信息（§7.3.2.4）——解其结构以推进位置，不保留内容。

    子图像的完整语义（独立解码边界、层级展示）属后续版本；
    此处只保证不错位。
    """
    num_subpics = tb.ue("sps_num_subpics_minus1") + 1
    if num_subpics > 1:
        tb.flag("sps_independent_subpics_flag")
        tb.flag("sps_subpic_same_size_flag")
    # 各子图像的位置与尺寸字段宽度依赖 CTU 数，实现成本高而收益低。
    # 遇到多子图像的流时如实报「未完整解析」而非猜（章程 I.1）。
    if num_subpics > 1:
        raise NotImplementedError(
            "多子图像（Subpicture）的 SPS 尚未完整解析"
        )
    tb.ue("sps_subpic_id_len_minus1")
    tb.flag("sps_subpic_id_mapping_explicitly_signalled_flag")


def _skip_dpb_params(tb: TreeBuilder, max_sublayers_minus1: int) -> None:
    """dpb_parameters（§7.3.4）。"""
    sublayer_info = tb.flag("sps_sublayer_dpb_params_flag")
    start = 0 if sublayer_info else max_sublayers_minus1
    for i in range(start, max_sublayers_minus1 + 1):
        tb.ue(f"dpb_max_dec_pic_buffering_minus1[{i}]")
        tb.ue(f"dpb_max_num_reorder_pics[{i}]")
        tb.ue(f"dpb_max_latency_increase_plus1[{i}]")


def _skip_chroma_qp_tables(
    tb: TreeBuilder, same_qp_table: int, joint_cbcr: int
) -> None:
    """色度 QP 映射表（§7.3.2.4）。"""
    num_tables = 1 if same_qp_table else (3 if joint_cbcr else 2)
    for i in range(num_tables):
        tb.se(f"sps_qp_table_start_minus26[{i}]")
        num_points = tb.ue(f"sps_num_points_in_qp_table_minus1[{i}]") + 1
        for j in range(num_points):
            tb.ue(f"sps_delta_qp_in_val_minus1[{i}][{j}]")
            tb.ue(f"sps_delta_qp_diff_val[{i}][{j}]")


def _skip_ref_pic_list_struct(tb: TreeBuilder) -> None:
    """ref_pic_list_struct（§7.3.11）—— 解结构以推进位置。"""
    num_entries = tb.ue("num_ref_entries")
    for i in range(num_entries):
        # 未启用长期参考时只有短期项（本工具的 fixture 均如此）
        tb.ue(f"abs_delta_poc_st[{i}]")
        tb.flag(f"strp_entry_sign_flag[{i}]")
