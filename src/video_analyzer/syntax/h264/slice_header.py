"""slice header 解析（T043、H.264 §7.3.3）。

**需要 SPS/PPS 上下文**才能解析 —— 这是 H.264 语法的特点：
同一段比特的含义取决于当前激活的参数集。故 parse 接口要求传入二者，
而参数集的正确关联由 activation.py 负责（FR-012）。

不解析 slice data（宏块层）—— 那是 FFmpeg side data 的职责（章程 II.3）。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.models.enums import FrameType, SliceType
from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.h264.pps import Pps
from video_analyzer.syntax.h264.sps import Sps
from video_analyzer.syntax.tree import TreeBuilder


@dataclass(frozen=True)
class SliceHeader:
    """slice header 关键字段。"""

    first_mb_in_slice: int
    slice_type_raw: int
    pic_parameter_set_id: int
    frame_num: int
    field_pic_flag: int
    bottom_field_flag: int
    idr_pic_id: int | None
    pic_order_cnt_lsb: int | None
    delta_pic_order_cnt_bottom: int | None
    delta_pic_order_cnt: tuple[int, ...]
    redundant_pic_cnt: int | None
    direct_spatial_mv_pred_flag: int | None
    num_ref_idx_l0_active: int
    num_ref_idx_l1_active: int
    num_ref_idx_active_override_flag: int
    cabac_init_idc: int | None
    slice_qp_delta: int
    slice_qs_delta: int | None
    disable_deblocking_filter_idc: int
    slice_alpha_c0_offset_div2: int
    slice_beta_offset_div2: int
    slice_group_change_cycle: int | None
    has_long_term_reference: bool
    has_mmco: bool
    has_ref_pic_list_modification: bool
    has_pred_weight_table: bool
    root: SyntaxNode

    @property
    def slice_type(self) -> SliceType:
        try:
            return SliceType(self.slice_type_raw)
        except ValueError:
            return SliceType.I

    @property
    def frame_type(self) -> FrameType:
        try:
            return SliceType(self.slice_type_raw).frame_type
        except ValueError:
            return FrameType.UNKNOWN

    @property
    def is_all_slices_same_type(self) -> bool:
        """slice_type 5–9 表示该图像全部 slice 同类型。"""
        return self.slice_type_raw >= 5

    def slice_qp(self, pps: Pps) -> int:
        """SliceQPY = 26 + pic_init_qp_minus26 + slice_qp_delta（§7.4.3）。"""
        return pps.pic_init_qp + self.slice_qp_delta

    @property
    def is_field(self) -> bool:
        return self.field_pic_flag == 1


def _parse_ref_pic_list_modification(
    tb: TreeBuilder, slice_type: int, l1_needed: bool
) -> bool:
    """§7.3.3.1。返回是否存在任何修改。"""
    # 元素名不带下标 —— ffmpeg CBS 对这个循环不加索引后缀
    # （对 luma_weight_l0_flag 之类却加），为 SC-004 比对与之对齐。
    def _one_list(suffix: str) -> bool:
        if not tb.flag(f"ref_pic_list_modification_flag_{suffix}"):
            return False
        with tb.structure(f"ref_pic_list_modification_{suffix}"):
            for _ in range(65):  # 上限防御损坏码流
                op = tb.ue("modification_of_pic_nums_idc")
                if op == 3:
                    break
                if op in (0, 1):
                    tb.ue("abs_diff_pic_num_minus1")
                elif op == 2:
                    tb.ue("long_term_pic_num")
        return True

    found = False
    base = slice_type % 5
    if base not in (2, 4):  # 非 I/SI
        found |= _one_list("l0")
    if l1_needed:
        found |= _one_list("l1")
    return found


def _parse_pred_weight_table(
    tb: TreeBuilder,
    *,
    chroma_array_type: int,
    num_l0: int,
    num_l1: int,
    slice_type_base: int,
) -> None:
    """§7.3.3.2 加权预测表。"""
    with tb.structure("pred_weight_table"):
        tb.ue("luma_log2_weight_denom")
        if chroma_array_type != 0:
            tb.ue("chroma_log2_weight_denom")
        for i in range(num_l0):
            if tb.flag(f"luma_weight_l0_flag[{i}]"):
                tb.se(f"luma_weight_l0[{i}]")
                tb.se(f"luma_offset_l0[{i}]")
            if chroma_array_type != 0:
                if tb.flag(f"chroma_weight_l0_flag[{i}]"):
                    for j in range(2):
                        tb.se(f"chroma_weight_l0[{i}][{j}]")
                        tb.se(f"chroma_offset_l0[{i}][{j}]")
        if slice_type_base == 1:  # B
            for i in range(num_l1):
                if tb.flag(f"luma_weight_l1_flag[{i}]"):
                    tb.se(f"luma_weight_l1[{i}]")
                    tb.se(f"luma_offset_l1[{i}]")
                if chroma_array_type != 0:
                    if tb.flag(f"chroma_weight_l1_flag[{i}]"):
                        for j in range(2):
                            tb.se(f"chroma_weight_l1[{i}][{j}]")
                            tb.se(f"chroma_offset_l1[{i}][{j}]")


def _parse_dec_ref_pic_marking(
    tb: TreeBuilder, *, is_idr: bool
) -> tuple[bool, bool]:
    """§7.3.3.3。返回 (含长期参考, 含 MMCO)。"""
    has_long_term = False
    has_mmco = False
    with tb.structure("dec_ref_pic_marking"):
        if is_idr:
            tb.flag("no_output_of_prior_pics_flag")
            if tb.flag("long_term_reference_flag"):
                has_long_term = True
        else:
            if tb.flag("adaptive_ref_pic_marking_mode_flag"):
                has_mmco = True
                # 元素名不带下标，与 ffmpeg CBS 一致（同 ref_pic_list_modification）
                for _ in range(65):  # 上限防御损坏码流
                    op = tb.ue("memory_management_control_operation")
                    if op == 0:
                        break
                    if op in (1, 3):
                        tb.ue("difference_of_pic_nums_minus1")
                    if op == 2:
                        tb.ue("long_term_pic_num")
                    if op in (3, 6):
                        tb.ue("long_term_frame_idx")
                        has_long_term = True
                    if op == 4:
                        tb.ue("max_long_term_frame_idx_plus1")
    return has_long_term, has_mmco


def parse_slice_header(
    rbsp_body: bytes,
    base_bit_offset: int,
    *,
    sps: Sps,
    pps: Pps,
    nal_type: int,
    nal_ref_idc: int,
) -> SliceHeader:
    """解析 slice header。

    :param sps: 该 slice 引用的 PPS 所引用的 SPS
    :param pps: 该 slice 引用的 PPS（由 activation 解析 pic_parameter_set_id 后提供）
    :param nal_type: 5=IDR，1=非 IDR
    """
    is_idr = nal_type == 5
    rbsp = extract_rbsp(rbsp_body)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    # ChromaArrayType（§7.4.2.1.1）：separate_colour_plane 时为 0
    chroma_array_type = (
        0 if sps.separate_colour_plane_flag else sps.chroma_format_idc
    )

    with tb.structure("slice_header"):
        first_mb = tb.ue("first_mb_in_slice")
        slice_type_raw = tb.ue("slice_type")
        pps_id = tb.ue("pic_parameter_set_id")

        if sps.separate_colour_plane_flag:
            tb.u("colour_plane_id", 2)

        frame_num = tb.u("frame_num", sps.log2_max_frame_num)

        field_pic_flag = 0
        bottom_field_flag = 0
        if not sps.frame_mbs_only_flag:
            field_pic_flag = tb.flag("field_pic_flag")
            if field_pic_flag:
                bottom_field_flag = tb.flag("bottom_field_flag")

        idr_pic_id = tb.ue("idr_pic_id") if is_idr else None

        pic_order_cnt_lsb = None
        delta_pic_order_cnt_bottom = None
        delta_pic_order_cnt: list[int] = []
        if sps.pic_order_cnt_type == 0:
            pic_order_cnt_lsb = tb.u(
                "pic_order_cnt_lsb", sps.log2_max_pic_order_cnt_lsb
            )
            if pps.bottom_field_pic_order_in_frame_present_flag and not field_pic_flag:
                delta_pic_order_cnt_bottom = tb.se("delta_pic_order_cnt_bottom")
        elif sps.pic_order_cnt_type == 1 and not sps.delta_pic_order_always_zero_flag:
            delta_pic_order_cnt.append(tb.se("delta_pic_order_cnt[0]"))
            if pps.bottom_field_pic_order_in_frame_present_flag and not field_pic_flag:
                delta_pic_order_cnt.append(tb.se("delta_pic_order_cnt[1]"))

        redundant_pic_cnt = (
            tb.ue("redundant_pic_cnt") if pps.redundant_pic_cnt_present_flag else None
        )

        base = slice_type_raw % 5
        direct_spatial = tb.flag("direct_spatial_mv_pred_flag") if base == 1 else None

        num_l0 = pps.num_ref_idx_l0_default_active
        num_l1 = pps.num_ref_idx_l1_default_active
        override = 0
        if base in (0, 1, 3):  # P/B/SP
            override = tb.flag("num_ref_idx_active_override_flag")
            if override:
                num_l0 = tb.ue("num_ref_idx_l0_active_minus1") + 1
                if base == 1:
                    num_l1 = tb.ue("num_ref_idx_l1_active_minus1") + 1

        has_rplm = _parse_ref_pic_list_modification(tb, slice_type_raw, base == 1)

        has_pwt = False
        if (pps.weighted_pred_flag and base in (0, 3)) or (
            pps.weighted_bipred_idc == 1 and base == 1
        ):
            has_pwt = True
            _parse_pred_weight_table(
                tb,
                chroma_array_type=chroma_array_type,
                num_l0=num_l0,
                num_l1=num_l1,
                slice_type_base=base,
            )

        has_long_term = False
        has_mmco = False
        if nal_ref_idc != 0:
            has_long_term, has_mmco = _parse_dec_ref_pic_marking(tb, is_idr=is_idr)

        cabac_init_idc = None
        if pps.entropy_coding_mode_flag and base not in (2, 4):
            cabac_init_idc = tb.ue("cabac_init_idc")

        slice_qp_delta = tb.se("slice_qp_delta")

        slice_qs_delta = None
        if base in (3, 4):  # SP/SI
            tb.flag("sp_for_switch_flag")
            slice_qs_delta = tb.se("slice_qs_delta")

        disable_deblocking = 0
        alpha_offset = 0
        beta_offset = 0
        if pps.deblocking_filter_control_present_flag:
            disable_deblocking = tb.ue("disable_deblocking_filter_idc")
            if disable_deblocking != 1:
                alpha_offset = tb.se("slice_alpha_c0_offset_div2")
                beta_offset = tb.se("slice_beta_offset_div2")

        slice_group_change_cycle = None
        if pps.num_slice_groups > 1 and pps.slice_group_map_type in (3, 4, 5):
            # 位宽 = Ceil(Log2(PicSizeInMapUnits ÷ SliceGroupChangeRate + 1))
            pic_size_in_map_units = sps.pic_width_in_mbs * sps.pic_height_in_map_units
            bits = max(1, (pic_size_in_map_units).bit_length())
            slice_group_change_cycle = tb.u("slice_group_change_cycle", bits)

        # CABAC 模式下 slice_data() 起始前须字节对齐（§7.3.4）。
        # 与 slice_type 无关 —— 只取决于 entropy_coding_mode_flag，
        # I slice 同样有这些位。
        # 严格说它们属于 slice_data 而非 header，但 trace_headers 把它们
        # 归在 Slice Header 段落输出，故一并解析以保持比对一致。
        if pps.entropy_coding_mode_flag:
            while not reader.is_byte_aligned():
                tb.flag("cabac_alignment_one_bit")

    return SliceHeader(
        first_mb_in_slice=first_mb,
        slice_type_raw=slice_type_raw,
        pic_parameter_set_id=pps_id,
        frame_num=frame_num,
        field_pic_flag=field_pic_flag,
        bottom_field_flag=bottom_field_flag,
        idr_pic_id=idr_pic_id,
        pic_order_cnt_lsb=pic_order_cnt_lsb,
        delta_pic_order_cnt_bottom=delta_pic_order_cnt_bottom,
        delta_pic_order_cnt=tuple(delta_pic_order_cnt),
        redundant_pic_cnt=redundant_pic_cnt,
        direct_spatial_mv_pred_flag=direct_spatial,
        num_ref_idx_l0_active=num_l0,
        num_ref_idx_l1_active=num_l1,
        num_ref_idx_active_override_flag=override,
        cabac_init_idc=cabac_init_idc,
        slice_qp_delta=slice_qp_delta,
        slice_qs_delta=slice_qs_delta,
        disable_deblocking_filter_idc=disable_deblocking,
        slice_alpha_c0_offset_div2=alpha_offset,
        slice_beta_offset_div2=beta_offset,
        slice_group_change_cycle=slice_group_change_cycle,
        has_long_term_reference=has_long_term,
        has_mmco=has_mmco,
        has_ref_pic_list_modification=has_rplm,
        has_pred_weight_table=has_pwt,
        root=tb.root(),
    )
