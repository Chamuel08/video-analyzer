"""HEVC slice segment header 解析（§7.3.6.1）。

**需要 SPS/PPS 上下文** —— 与 H.264 同理，同一段比特的含义取决于
激活的参数集。HEVC 更甚：`num_extra_slice_header_bits`、
`dependent_slice_segments_enabled_flag`、tile/WPP 配置都影响解析路径。

不解析 slice data（CTU 层）—— 那是 libde265 的职责（章程 II.3）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from video_analyzer.models.enums import FrameType
from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.hevc.pps import Pps
from video_analyzer.syntax.hevc.sps import Sps
from video_analyzer.syntax.hevc.st_rps import parse_short_term_ref_pic_set
from video_analyzer.syntax.tree import TreeBuilder

# slice_type（§7.4.7.1）
SLICE_B, SLICE_P, SLICE_I = 0, 1, 2

_FRAME_TYPES = {SLICE_B: FrameType.B, SLICE_P: FrameType.P, SLICE_I: FrameType.I}

# nal_unit_type 范围（§7.4.2.2）
IRAP_TYPES = frozenset(range(16, 24))
IDR_TYPES = frozenset({19, 20})  # IDR_W_RADL, IDR_N_LP
BLA_TYPES = frozenset({16, 17, 18})
CRA_TYPE = 21


@dataclass(frozen=True)
class SliceHeader:
    """HEVC slice segment header 关键字段。"""

    first_slice_segment_in_pic_flag: int
    dependent_slice_segment_flag: int
    slice_segment_address: int
    slice_pic_parameter_set_id: int
    slice_type_raw: int
    slice_pic_order_cnt_lsb: int | None
    slice_sao_luma_flag: int
    slice_sao_chroma_flag: int
    slice_temporal_mvp_enabled_flag: int
    num_ref_idx_l0_active: int
    num_ref_idx_l1_active: int
    slice_qp_delta: int
    slice_cb_qp_offset: int
    slice_cr_qp_offset: int
    deblocking_filter_disabled_flag: int
    slice_beta_offset_div2: int
    slice_tc_offset_div2: int
    slice_loop_filter_across_slices_enabled_flag: int
    num_entry_point_offsets: int
    five_minus_max_num_merge_cand: int | None
    collocated_from_l0_flag: int | None
    mvd_l1_zero_flag: int | None
    cabac_init_flag: int | None
    has_pred_weight_table: bool
    has_ref_pic_list_modification: bool
    short_term_ref_pic_set_sps_flag: int | None
    root: SyntaxNode

    @property
    def frame_type(self) -> FrameType:
        return _FRAME_TYPES.get(self.slice_type_raw, FrameType.UNKNOWN)

    @property
    def is_dependent(self) -> bool:
        """依赖 slice segment —— 不携带完整头，继承前一个独立 segment。"""
        return bool(self.dependent_slice_segment_flag)

    def slice_qp(self, pps: Pps) -> int:
        """SliceQpY = 26 + init_qp_minus26 + slice_qp_delta（§7.4.7.1）。"""
        return pps.init_qp + self.slice_qp_delta


def _parse_ref_pic_lists_modification(
    tb: TreeBuilder, *, slice_type: int, num_pic_total_curr: int, num_l0: int, num_l1: int
) -> bool:
    """§7.3.6.2。返回是否存在修改。"""
    if num_pic_total_curr <= 1:
        return False
    found = False
    with tb.structure("ref_pic_lists_modification"):
        nbits = max(1, (num_pic_total_curr - 1).bit_length())
        if tb.flag("ref_pic_list_modification_flag_l0"):
            found = True
            for i in range(num_l0):
                tb.u(f"list_entry_l0[{i}]", nbits)
        if slice_type == SLICE_B:
            if tb.flag("ref_pic_list_modification_flag_l1"):
                found = True
                for i in range(num_l1):
                    tb.u(f"list_entry_l1[{i}]", nbits)
    return found


def _parse_pred_weight_table(
    tb: TreeBuilder,
    *,
    chroma_array_type: int,
    slice_type: int,
    num_l0: int,
    num_l1: int,
) -> None:
    """§7.3.6.3 加权预测表。"""
    with tb.structure("pred_weight_table"):
        tb.ue("luma_log2_weight_denom")
        if chroma_array_type != 0:
            tb.se("delta_chroma_log2_weight_denom")

        for tag, count in (("l0", num_l0), ("l1", num_l1 if slice_type == SLICE_B else 0)):
            if count == 0:
                continue
            luma_flags = [
                tb.flag(f"luma_weight_{tag}_flag[{i}]") for i in range(count)
            ]
            chroma_flags = []
            if chroma_array_type != 0:
                chroma_flags = [
                    tb.flag(f"chroma_weight_{tag}_flag[{i}]") for i in range(count)
                ]
            for i in range(count):
                if luma_flags[i]:
                    tb.se(f"delta_luma_weight_{tag}[{i}]")
                    tb.se(f"luma_offset_{tag}[{i}]")
                if chroma_flags and chroma_flags[i]:
                    for j in range(2):
                        tb.se(f"delta_chroma_weight_{tag}[{i}][{j}]")
                        tb.se(f"delta_chroma_offset_{tag}[{i}][{j}]")


def parse_slice_header(
    rbsp_body: bytes,
    base_bit_offset: int,
    *,
    sps: Sps,
    pps: Pps,
    nal_type: int,
) -> SliceHeader:
    """解析 HEVC slice segment header。

    :param nal_type: NAL 类型 —— 决定是否读 no_output_of_prior_pics_flag
        以及 POC 相关字段（IRAP 与非 IRAP 路径不同）
    """
    rbsp = extract_rbsp(rbsp_body)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    is_irap = nal_type in IRAP_TYPES
    is_idr = nal_type in IDR_TYPES
    chroma_array_type = 0 if sps.separate_colour_plane_flag else sps.chroma_format_idc

    with tb.structure("slice_segment_header"):
        first_slice = tb.flag("first_slice_segment_in_pic_flag")
        if is_irap:
            tb.flag("no_output_of_prior_pics_flag")
        pps_id = tb.ue("slice_pic_parameter_set_id")

        dependent = 0
        segment_address = 0
        if not first_slice:
            if pps.dependent_slice_segments_enabled_flag:
                dependent = tb.flag("dependent_slice_segment_flag")
            # 地址位宽 = Ceil(Log2(PicSizeInCtbsY))
            pic_size_in_ctbs = sps.ctb_width * sps.ctb_height
            nbits = max(1, (pic_size_in_ctbs - 1).bit_length())
            segment_address = tb.u("slice_segment_address", nbits)

        # 依赖 slice 到此结束 —— 其余字段继承前一个独立 segment
        if dependent:
            _parse_entry_points(tb, pps)
            _parse_header_extension(tb, pps)
            _byte_alignment(tb)
            return _make_header(
                tb, first_slice=first_slice, dependent=1,
                segment_address=segment_address, pps_id=pps_id,
                slice_type_raw=SLICE_I, pps=pps,
            )

        for i in range(pps.num_extra_slice_header_bits):
            tb.flag(f"slice_reserved_flag[{i}]")

        slice_type = tb.ue("slice_type")
        if pps.output_flag_present_flag:
            tb.flag("pic_output_flag")
        if sps.separate_colour_plane_flag:
            tb.u("colour_plane_id", 2)

        poc_lsb = None
        st_rps_sps_flag = None
        num_pic_total_curr = 0
        # tmvp 在 inter 分支里才读 —— I slice 不进那条路径，
        # 故须预先初始化（否则 _make_header 引用时 UnboundLocalError，
        # 表现为 IRAP 帧整个解析失败）
        tmvp = 0
        if not is_idr:
            poc_lsb = tb.u(
                "slice_pic_order_cnt_lsb", sps.log2_max_pic_order_cnt_lsb
            )
            st_rps_sps_flag = tb.flag("short_term_ref_pic_set_sps_flag")
            if not st_rps_sps_flag:
                num_delta = parse_short_term_ref_pic_set(
                    tb,
                    st_rps_idx=sps.num_short_term_ref_pic_sets,
                    num_short_term_ref_pic_sets=sps.num_short_term_ref_pic_sets,
                )
                num_pic_total_curr = _count_curr_pics(tb)
            elif sps.num_short_term_ref_pic_sets > 1:
                nbits = max(1, (sps.num_short_term_ref_pic_sets - 1).bit_length())
                tb.u("short_term_ref_pic_set_idx", nbits)

            if sps.long_term_ref_pics_present_flag:
                _parse_long_term(tb, sps)

            if sps.sps_temporal_mvp_enabled_flag:
                tb.flag("slice_temporal_mvp_enabled_flag")

        sao_luma = sao_chroma = 0
        if sps.sample_adaptive_offset_enabled_flag:
            sao_luma = tb.flag("slice_sao_luma_flag")
            if chroma_array_type != 0:
                sao_chroma = tb.flag("slice_sao_chroma_flag")

        num_l0 = pps.num_ref_idx_l0_default_active
        num_l1 = pps.num_ref_idx_l1_default_active
        five_minus_merge = None
        collocated_l0 = None
        mvd_l1_zero = None
        cabac_init = None
        has_rplm = False
        has_pwt = False

        if slice_type in (SLICE_P, SLICE_B):
            if tb.flag("num_ref_idx_active_override_flag"):
                num_l0 = tb.ue("num_ref_idx_l0_active_minus1") + 1
                if slice_type == SLICE_B:
                    num_l1 = tb.ue("num_ref_idx_l1_active_minus1") + 1

            if pps.lists_modification_present_flag:
                has_rplm = _parse_ref_pic_lists_modification(
                    tb, slice_type=slice_type,
                    num_pic_total_curr=num_pic_total_curr,
                    num_l0=num_l0, num_l1=num_l1,
                )
            if slice_type == SLICE_B:
                mvd_l1_zero = tb.flag("mvd_l1_zero_flag")
            if pps.cabac_init_present_flag:
                cabac_init = tb.flag("cabac_init_flag")

            # collocated 图像 —— 仅当 temporal MVP 启用
            tmvp = tb.root().get_int("slice_temporal_mvp_enabled_flag")
            if tmvp:
                if slice_type == SLICE_B:
                    collocated_l0 = tb.flag("collocated_from_l0_flag")
                else:
                    collocated_l0 = 1
                use_l0 = collocated_l0 if slice_type == SLICE_B else 1
                ref_count = num_l0 if use_l0 else num_l1
                if ref_count > 1:
                    tb.ue("collocated_ref_idx")

            if (pps.weighted_pred_flag and slice_type == SLICE_P) or (
                pps.weighted_bipred_flag and slice_type == SLICE_B
            ):
                has_pwt = True
                _parse_pred_weight_table(
                    tb, chroma_array_type=chroma_array_type,
                    slice_type=slice_type, num_l0=num_l0, num_l1=num_l1,
                )
            five_minus_merge = tb.ue("five_minus_max_num_merge_cand")
            # 范围校验（§7.4.7.1：合法值 0–4）。越界说明数据已损坏，
            # 继续读就是在读垃圾 —— 报错让上层标记该 NAL 失败（章程 I）。
            # ffmpeg CBS 也在此处校验，故这也是 SC-201 比对一致的前提。
            if five_minus_merge > 4:
                from video_analyzer.syntax.errors import SyntaxParseError

                raise SyntaxParseError(
                    f"five_minus_max_num_merge_cand 越界：{five_minus_merge}"
                    "（合法 0–4），码流已损坏",
                    code="VALUE_OUT_OF_RANGE",
                    bit_offset=tb.reader.pos,
                )

        qp_delta = tb.se("slice_qp_delta")
        cb_offset = cr_offset = 0
        if pps.pps_slice_chroma_qp_offsets_present_flag:
            cb_offset = tb.se("slice_cb_qp_offset")
            cr_offset = tb.se("slice_cr_qp_offset")

        deblock_disabled = pps.pps_deblocking_filter_disabled_flag
        beta = pps.pps_beta_offset_div2
        tc = pps.pps_tc_offset_div2
        if pps.deblocking_filter_override_enabled_flag:
            if tb.flag("deblocking_filter_override_flag"):
                deblock_disabled = tb.flag("slice_deblocking_filter_disabled_flag")
                if not deblock_disabled:
                    beta = tb.se("slice_beta_offset_div2")
                    tc = tb.se("slice_tc_offset_div2")

        across_slices = pps.pps_loop_filter_across_slices_enabled_flag
        if pps.pps_loop_filter_across_slices_enabled_flag and (
            sao_luma or sao_chroma or not deblock_disabled
        ):
            across_slices = tb.flag(
                "slice_loop_filter_across_slices_enabled_flag"
            )

        num_entry = _parse_entry_points(tb, pps)
        _parse_header_extension(tb, pps)
        _byte_alignment(tb)

    return _make_header(
        tb, first_slice=first_slice, dependent=dependent,
        segment_address=segment_address, pps_id=pps_id,
        slice_type_raw=slice_type, pps=pps,
        poc_lsb=poc_lsb, sao_luma=sao_luma, sao_chroma=sao_chroma,
        num_l0=num_l0, num_l1=num_l1, qp_delta=qp_delta,
        cb_offset=cb_offset, cr_offset=cr_offset,
        deblock_disabled=deblock_disabled, beta=beta, tc=tc,
        across_slices=across_slices, num_entry=num_entry,
        five_minus_merge=five_minus_merge, collocated_l0=collocated_l0,
        mvd_l1_zero=mvd_l1_zero, cabac_init=cabac_init,
        temporal_mvp=tmvp or 0,
        has_pwt=has_pwt, has_rplm=has_rplm,
        st_rps_sps_flag=st_rps_sps_flag,
    )


# ------------------------------------------------------------ 辅助


def _parse_entry_points(tb: TreeBuilder, pps: Pps) -> int:
    """tile / WPP 的入口点偏移（§7.3.6.1）。

    仅当启用 tile 或 WPP 时存在 —— 它们是 HEVC 的并行工具，
    入口点让解码器能并行处理各 tile 行 / CTB 行。
    """
    if not (pps.tiles_enabled_flag or pps.entropy_coding_sync_enabled_flag):
        return 0
    num = tb.ue("num_entry_point_offsets")
    if num > 0:
        offset_len = tb.ue("offset_len_minus1") + 1
        for i in range(num):
            tb.u(f"entry_point_offset_minus1[{i}]", offset_len)
    return num


def _parse_header_extension(tb: TreeBuilder, pps: Pps) -> None:
    if not pps.slice_segment_header_extension_present_flag:
        return
    length = tb.ue("slice_segment_header_extension_length")
    for i in range(length):
        tb.u(f"slice_segment_header_extension_data_byte[{i}]", 8)


def _byte_alignment(tb: TreeBuilder) -> None:
    """byte_alignment()（§7.3.2.11）—— slice data 前的对齐。

    元素名与 ffmpeg CBS 一致（alignment_bit_equal_to_one/zero），
    是 SC-201 比对的一部分。
    """
    tb.flag("alignment_bit_equal_to_one")
    while not tb.reader.is_byte_aligned():
        tb.flag("alignment_bit_equal_to_zero")


def _make_header(tb: TreeBuilder, **kw) -> SliceHeader:
    """构造 SliceHeader —— 参数太多，用关键字聚合避免位置错乱。"""
    return SliceHeader(
        first_slice_segment_in_pic_flag=kw["first_slice"],
        dependent_slice_segment_flag=kw["dependent"],
        slice_segment_address=kw["segment_address"],
        slice_pic_parameter_set_id=kw["pps_id"],
        slice_type_raw=kw["slice_type_raw"],
        slice_pic_order_cnt_lsb=kw.get("poc_lsb"),
        slice_sao_luma_flag=kw.get("sao_luma", 0),
        slice_sao_chroma_flag=kw.get("sao_chroma", 0),
        slice_temporal_mvp_enabled_flag=kw.get("temporal_mvp", 0),
        num_ref_idx_l0_active=kw.get("num_l0", 0),
        num_ref_idx_l1_active=kw.get("num_l1", 0),
        slice_qp_delta=kw.get("qp_delta", 0),
        slice_cb_qp_offset=kw.get("cb_offset", 0),
        slice_cr_qp_offset=kw.get("cr_offset", 0),
        deblocking_filter_disabled_flag=kw.get("deblock_disabled", 0),
        slice_beta_offset_div2=kw.get("beta", 0),
        slice_tc_offset_div2=kw.get("tc", 0),
        slice_loop_filter_across_slices_enabled_flag=kw.get("across_slices", 0),
        num_entry_point_offsets=kw.get("num_entry", 0),
        five_minus_max_num_merge_cand=kw.get("five_minus_merge"),
        collocated_from_l0_flag=kw.get("collocated_l0"),
        mvd_l1_zero_flag=kw.get("mvd_l1_zero"),
        cabac_init_flag=kw.get("cabac_init"),
        has_pred_weight_table=kw.get("has_pwt", False),
        has_ref_pic_list_modification=kw.get("has_rplm", False),
        short_term_ref_pic_set_sps_flag=kw.get("st_rps_sps_flag"),
        root=tb.root(),
    )


def _count_curr_pics(tb: TreeBuilder) -> int:
    """从刚解析的 st_rps 统计 NumPicTotalCurr（§7.4.7.2）。

    = 被当前图像使用的短期参考图像数。用于判断是否需要
    ref_pic_lists_modification（NumPicTotalCurr > 1 才有）。
    """
    root = tb.root()
    total = 0
    for node in root.walk():
        if node.name.startswith("used_by_curr_pic_s") and node.value:
            total += 1
    return total


def _parse_long_term(tb: TreeBuilder, sps: Sps) -> None:
    """长期参考图像（§7.3.6.1）。

    v0.2 的 fixture 不含长期参考（x265 默认不用），
    故这条路径未经 trace 比对验证 —— 实现按标准写，
    但若遇到实际使用长期参考的流，需补比对测试。
    """
    num_lt_sps = 0
    num_lt_pics = 0
    if sps.num_long_term_ref_pics_sps > 0:
        num_lt_sps = tb.ue("num_long_term_sps")
    num_lt_pics = tb.ue("num_long_term_pics")
    for i in range(num_lt_sps + num_lt_pics):
        if i < num_lt_sps:
            if sps.num_long_term_ref_pics_sps > 1:
                nbits = max(1, (sps.num_long_term_ref_pics_sps - 1).bit_length())
                tb.u(f"lt_idx_sps[{i}]", nbits)
        else:
            tb.u(f"poc_lsb_lt[{i}]", sps.log2_max_pic_order_cnt_lsb)
            tb.flag(f"used_by_curr_pic_lt_flag[{i}]")
        if tb.flag(f"delta_poc_msb_present_flag[{i}]"):
            tb.ue(f"delta_poc_msb_cycle_lt[{i}]")
