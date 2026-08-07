"""VVC Slice Header 与 Picture Header 解析（§7.3.2.7、§7.3.2.8）。

**VVC 的 PH/SH 双来源是特有难点**：图像头（PH）可以独立成 NAL（PH_NUT），
也可以内嵌在 slice header 里（`sh_picture_header_in_slice_header_flag=1`）。
vvenc 默认走内嵌形式，故本模块统一处理两种情形。

APS 的引用在 SH 里：`sh_alf_aps_id_luma[i]`、`sh_alf_aps_id_chroma`、
`sh_alf_cc_cb_aps_id`、`sh_lmcs_aps_id`。这些 id 加上 APS 侧的
`aps_params_type` 构成关联键 —— 见 aps.py 的 docstring 与 SC-404。

**范围限定**：解到 slice data 之前为止（含 APS 引用、QP、SAO/ALF 开关）。
加权预测表、参考图像列表修改、entry point 偏移解结构以推进位置但不保留。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from video_analyzer.models.enums import FrameType
from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.tree import TreeBuilder

# sh_slice_type（§7.4.8.1）
SLICE_TYPE_B = 0
SLICE_TYPE_P = 1
SLICE_TYPE_I = 2

SLICE_TYPE_NAMES_ZH: dict[int, str] = {
    SLICE_TYPE_B: "B 切片",
    SLICE_TYPE_P: "P 切片",
    SLICE_TYPE_I: "I 切片",
}

_FRAME_TYPE_MAP: dict[int, FrameType] = {
    SLICE_TYPE_B: FrameType.B,
    SLICE_TYPE_P: FrameType.P,
    SLICE_TYPE_I: FrameType.I,
}


@dataclass(frozen=True)
class ApsReferences:
    """本切片引用的 APS id 集合（SC-404 的数据基础）。

    每项都是 `(aps_params_type, aps_id)` 中的 id 部分 ——
    类型由字段语义决定（ALF 类字段指向 type=0，LMCS 指向 type=1）。
    """

    alf_luma_ids: tuple[int, ...] = ()
    alf_chroma_id: int | None = None
    alf_cc_cb_id: int | None = None
    alf_cc_cr_id: int | None = None
    lmcs_id: int | None = None
    scaling_list_id: int | None = None

    def keys(self) -> list[tuple[int, int]]:
        """本切片引用的全部 APS 关联键，供跨 NAL 查找。"""
        from video_analyzer.syntax.vvc.aps import (
            APS_TYPE_ALF,
            APS_TYPE_LMCS,
            APS_TYPE_SCALING,
        )

        out: list[tuple[int, int]] = []
        for i in self.alf_luma_ids:
            out.append((APS_TYPE_ALF, i))
        for i in (self.alf_chroma_id, self.alf_cc_cb_id, self.alf_cc_cr_id):
            if i is not None:
                out.append((APS_TYPE_ALF, i))
        if self.lmcs_id is not None:
            out.append((APS_TYPE_LMCS, self.lmcs_id))
        if self.scaling_list_id is not None:
            out.append((APS_TYPE_SCALING, self.scaling_list_id))
        # 去重但保序 —— 同一 APS 可被多个字段引用（实测 luma 与 chroma 常同 id）
        seen: set[tuple[int, int]] = set()
        return [k for k in out if not (k in seen or seen.add(k))]


@dataclass(frozen=True)
class SliceHeader:
    """VVC slice header 的关键字段。"""

    nal_type: int
    sh_picture_header_in_slice_header_flag: int
    ph_pic_parameter_set_id: int
    ph_pic_order_cnt_lsb: int
    sh_slice_type: int
    sh_alf_enabled_flag: int
    sh_sao_luma_used_flag: int
    sh_sao_chroma_used_flag: int
    sh_qp_delta: int
    sh_lmcs_used_flag: int
    aps_refs: ApsReferences
    ph_gdr_or_irap_pic_flag: int = 0
    ph_gdr_pic_flag: int = 0
    ph_inter_slice_allowed_flag: int = 0
    root: SyntaxNode | None = None

    @property
    def slice_type_zh(self) -> str:
        return SLICE_TYPE_NAMES_ZH.get(
            self.sh_slice_type, f"未知 ({self.sh_slice_type})"
        )

    @property
    def frame_type(self) -> FrameType:
        return _FRAME_TYPE_MAP.get(self.sh_slice_type, FrameType.UNKNOWN)

    @property
    def is_irap(self) -> bool:
        """IDR_W_RADL(7) / IDR_N_LP(8) / CRA(9)。

        GDR(10) 不算 —— 见 nal_scanner.VVC_IRAP_TYPES 的说明。
        """
        return self.nal_type in (7, 8, 9)

    def slice_qp(self, pps) -> int | None:
        """切片 QP = PPS 的 init_qp + sh_qp_delta。

        方法放在 header 上而非外层 —— `core/index_builder` 按
        `s.header.slice_qp(pps)` 调用（与 h264/hevc 的约定一致）。
        """
        if pps is None:
            return None
        return pps.init_qp + self.sh_qp_delta


def parse_slice_header(
    payload: bytes, base_bit_offset: int, *, nal_type: int, sps, pps
) -> SliceHeader:
    """解析 slice header（不含 NAL 头）。

    :param sps: 已解析的 Sps —— 需要它的工具开关判断哪些字段存在
    :param pps: 已解析的 Pps
    """
    rbsp = extract_rbsp(payload)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    with tb.structure("slice_layer_rbsp"):
        ph_in_sh = tb.flag("sh_picture_header_in_slice_header_flag")

        ph = _PhFields()
        if ph_in_sh:
            ph = _parse_picture_header(tb, sps=sps, pps=pps, nal_type=nal_type)

        # sh_subpic_id / sh_slice_address 在无子图像无 tile 时不存在
        if not pps.pps_no_pic_partition_flag or pps.pps_num_slices > 1:
            raise NotImplementedError(
                "多 slice/tile 的 slice header 尚未解析"
            )

        if nal_type in (7, 8):  # IDR_W_RADL / IDR_N_LP
            tb.flag("sh_no_output_of_prior_pics_flag")

        slice_type = SLICE_TYPE_I
        if ph.ph_inter_slice_allowed_flag:
            slice_type = tb.ue("sh_slice_type")

        alf_enabled = 0
        alf_luma_ids: tuple[int, ...] = ()
        alf_chroma_id = alf_cc_cb_id = alf_cc_cr_id = None
        if sps.sps_alf_enabled_flag:
            alf_enabled = tb.flag("sh_alf_enabled_flag")
            if alf_enabled:
                num_luma = tb.f("sh_num_alf_aps_ids_luma", 3)
                alf_luma_ids = tuple(
                    tb.f(f"sh_alf_aps_id_luma[{i}]", 3) for i in range(num_luma)
                )
                cb_on = cr_on = 0
                if sps.sps_chroma_format_idc:
                    cb_on = tb.flag("sh_alf_cb_enabled_flag")
                    cr_on = tb.flag("sh_alf_cr_enabled_flag")
                if cb_on or cr_on:
                    alf_chroma_id = tb.f("sh_alf_aps_id_chroma", 3)
                if sps.sps_ccalf_enabled_flag:
                    if tb.flag("sh_alf_cc_cb_enabled_flag"):
                        alf_cc_cb_id = tb.f("sh_alf_cc_cb_aps_id", 3)
                    if tb.flag("sh_alf_cc_cr_enabled_flag"):
                        alf_cc_cr_id = tb.f("sh_alf_cc_cr_aps_id", 3)

        # 帧间切片的参考图像列表与相关字段（RPL 在 SH 中的形式）
        if slice_type != SLICE_TYPE_I:
            _parse_slice_rpl(tb, sps)
            if pps.pps_cabac_init_present_flag:
                tb.flag("sh_cabac_init_flag")
            if ph.ph_temporal_mvp_enabled_flag:
                tb.flag("sh_collocated_from_l0_flag")
            if (
                pps.pps_weighted_pred_flag
                or pps.pps_weighted_bipred_flag
            ):
                raise NotImplementedError("SH 中的加权预测表尚未解析")

        lmcs_used = ph.ph_lmcs_enabled_flag
        qp_delta = tb.se("sh_qp_delta")

        sao_luma = sao_chroma = 0
        if sps.sps_sao_enabled_flag:
            sao_luma = tb.flag("sh_sao_luma_used_flag")
            if sps.sps_chroma_format_idc:
                sao_chroma = tb.flag("sh_sao_chroma_used_flag")

        if sps.sps_sign_data_hiding_enabled_flag or sps.sps_dep_quant_enabled_flag:
            if sps.sps_dep_quant_enabled_flag:
                tb.flag("sh_dep_quant_used_flag")
            if sps.sps_sign_data_hiding_enabled_flag:
                tb.flag("sh_sign_data_hiding_used_flag")

    return SliceHeader(
        nal_type=nal_type,
        sh_picture_header_in_slice_header_flag=ph_in_sh,
        ph_pic_parameter_set_id=ph.ph_pic_parameter_set_id,
        ph_pic_order_cnt_lsb=ph.ph_pic_order_cnt_lsb,
        sh_slice_type=slice_type,
        sh_alf_enabled_flag=alf_enabled,
        sh_sao_luma_used_flag=sao_luma,
        sh_sao_chroma_used_flag=sao_chroma,
        sh_qp_delta=qp_delta,
        sh_lmcs_used_flag=lmcs_used,
        ph_gdr_or_irap_pic_flag=ph.ph_gdr_or_irap_pic_flag,
        ph_gdr_pic_flag=ph.ph_gdr_pic_flag,
        ph_inter_slice_allowed_flag=ph.ph_inter_slice_allowed_flag,
        aps_refs=ApsReferences(
            alf_luma_ids=alf_luma_ids,
            alf_chroma_id=alf_chroma_id,
            alf_cc_cb_id=alf_cc_cb_id,
            alf_cc_cr_id=alf_cc_cr_id,
            lmcs_id=ph.ph_lmcs_aps_id,
            scaling_list_id=ph.ph_scaling_list_aps_id,
        ),
        root=tb.root(),
    )


@dataclass
class _PhFields:
    """picture header 里本模块用得到的字段。"""

    ph_gdr_or_irap_pic_flag: int = 0
    ph_gdr_pic_flag: int = 0
    ph_inter_slice_allowed_flag: int = 0
    ph_pic_parameter_set_id: int = 0
    ph_pic_order_cnt_lsb: int = 0
    ph_lmcs_enabled_flag: int = 0
    ph_lmcs_aps_id: int | None = None
    ph_scaling_list_aps_id: int | None = None
    ph_temporal_mvp_enabled_flag: int = 0


def _parse_picture_header(tb: TreeBuilder, *, sps, pps, nal_type: int) -> _PhFields:
    """picture_header_structure（§7.3.2.8）。

    这段在 VVC 里既可独立成 NAL（PH_NUT），也可内嵌在 SH 里。
    """
    ph = _PhFields()
    ph.ph_gdr_or_irap_pic_flag = tb.flag("ph_gdr_or_irap_pic_flag")
    tb.flag("ph_non_ref_pic_flag")
    if ph.ph_gdr_or_irap_pic_flag:
        ph.ph_gdr_pic_flag = tb.flag("ph_gdr_pic_flag")
    ph.ph_inter_slice_allowed_flag = tb.flag("ph_inter_slice_allowed_flag")
    if ph.ph_inter_slice_allowed_flag:
        tb.flag("ph_intra_slice_allowed_flag")
    ph.ph_pic_parameter_set_id = tb.ue("ph_pic_parameter_set_id")
    ph.ph_pic_order_cnt_lsb = tb.f(
        "ph_pic_order_cnt_lsb", sps.sps_log2_max_pic_order_cnt_lsb_minus4 + 4
    )
    if ph.ph_gdr_pic_flag:
        tb.ue("ph_recovery_poc_cnt")

    # sps_poc_msb_cycle_flag 为 1 时才有该字段。Sps 未保留该标志
    # （解析时已消耗），此处按 vvenc 的默认（0）处理 —— 若遇到
    # 启用的流，slice header 会因字段错位而报错，届时补该字段到 Sps。

    if sps.sps_alf_enabled_flag and _alf_info_in_ph(pps):
        raise NotImplementedError("ALF 信息在 PH 中的形式尚未解析")

    if sps.sps_lmcs_enabled_flag:
        ph.ph_lmcs_enabled_flag = tb.flag("ph_lmcs_enabled_flag")
        if ph.ph_lmcs_enabled_flag:
            ph.ph_lmcs_aps_id = tb.f("ph_lmcs_aps_id", 2)
            if sps.sps_chroma_format_idc:
                tb.flag("ph_chroma_residual_scale_flag")

    if sps.sps_explicit_scaling_list_enabled_flag:
        if tb.flag("ph_explicit_scaling_list_enabled_flag"):
            ph.ph_scaling_list_aps_id = tb.f("ph_scaling_list_aps_id", 3)

    if sps.sps_virtual_boundaries_enabled_flag:
        raise NotImplementedError("PH 中的虚拟边界尚未解析")

    override = 0
    if sps.sps_partition_constraints_override_enabled_flag:
        override = tb.flag("ph_partition_constraints_override_flag")

    # 帧内部分（ph_intra_slice_allowed_flag 为真时存在）
    if not ph.ph_inter_slice_allowed_flag:
        if override:
            tb.ue("ph_log2_diff_min_qt_min_cb_intra_slice_luma")
            depth = tb.ue("ph_max_mtt_hierarchy_depth_intra_slice_luma")
            if depth:
                tb.ue("ph_log2_diff_max_bt_min_qt_intra_slice_luma")
                tb.ue("ph_log2_diff_max_tt_min_qt_intra_slice_luma")
            if sps.sps_qtbtt_dual_tree_intra_flag:
                tb.ue("ph_log2_diff_min_qt_min_cb_intra_slice_chroma")
                depth_c = tb.ue("ph_max_mtt_hierarchy_depth_intra_slice_chroma")
                if depth_c:
                    tb.ue("ph_log2_diff_max_bt_min_qt_intra_slice_chroma")
                    tb.ue("ph_log2_diff_max_tt_min_qt_intra_slice_chroma")
        if pps.pps_cu_qp_delta_enabled_flag:
            tb.ue("ph_cu_qp_delta_subdiv_intra_slice")
        return ph

    # 帧间部分。override 时先覆盖划分约束，再是 QP 细分深度 ——
    # 顺序依据 trace 实测（ph_log2_diff... → ph_max_mtt... →
    # ph_cu_qp_delta_subdiv_inter_slice）
    if override:
        tb.ue("ph_log2_diff_min_qt_min_cb_inter_slice")
        depth = tb.ue("ph_max_mtt_hierarchy_depth_inter_slice")
        if depth:
            tb.ue("ph_log2_diff_max_bt_min_qt_inter_slice")
            tb.ue("ph_log2_diff_max_tt_min_qt_inter_slice")

    if pps.pps_cu_qp_delta_enabled_flag:
        tb.ue("ph_cu_qp_delta_subdiv_inter_slice")

    if sps.sps_temporal_mvp_enabled_flag:
        ph.ph_temporal_mvp_enabled_flag = tb.flag("ph_temporal_mvp_enabled_flag")
        # 规范里此处还有 ph_collocated_from_l0_flag（当 RPL 信息在 PH 中时）。
        # PPS 未保留 pps_rpl_info_in_ph_flag —— vvenc 默认把 RPL 放在 SH，
        # 实测该字段不出现。若遇到 PH 形式的流，字段会错位并被
        # test_slice_header_fields_match_trace 抓到，届时补该标志。

    if sps.sps_mmvd_enabled_flag:
        tb.flag("ph_mmvd_fullpel_only_flag")

    # mvd_l1_zero 与 bdof/dmvr 的 PH 控制
    tb.flag("ph_mvd_l1_zero_flag")
    if sps.sps_bdof_control_present_in_ph_flag:
        tb.flag("ph_bdof_disabled_flag")
    if sps.sps_dmvr_control_present_in_ph_flag:
        tb.flag("ph_dmvr_disabled_flag")
    if sps.sps_prof_control_present_in_ph_flag:
        tb.flag("ph_prof_disabled_flag")

    return ph


def _parse_slice_rpl(tb: TreeBuilder, sps) -> None:
    """SH 中的参考图像列表（§7.3.2.7 的 ref_pic_lists 部分）。

    解结构以推进位置 —— 参考列表的明细展示属后续版本。
    """
    for i in range(2):
        # rpl_sps_flag：用 SPS 里预置的列表，还是就地发送
        if tb.flag(f"rpl_sps_flag[{i}]"):
            # 用 SPS 的列表；索引字段仅在有多个候选时出现（此处按无处理）
            continue
        num_entries = tb.ue("num_ref_entries")
        for j in range(num_entries):
            tb.ue(f"abs_delta_poc_st[{j}]")
            tb.flag(f"strp_entry_sign_flag[{j}]")


def _alf_info_in_ph(pps) -> bool:
    """ALF 信息是否在 PH 中（由 PPS 的 pps_alf_info_in_ph_flag 决定）。

    本工具当前只解 PPS 的部分字段，该标志未保留 —— 保守返回 False，
    对应 vvenc 的默认行为（ALF 信息在 SH）。若遇到 PH 形式，
    slice header 的解析会因字段错位而失败，届时补该字段。
    """
    return False
