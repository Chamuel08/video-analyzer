"""AV1 序列头解析（§5.5.1）。

AV1 的编码工具开关几乎全在序列头 —— 与 H.264 分散在 SPS/PPS、
HEVC 分散在 VPS/SPS/PPS 不同，AV1 集中在这一处。这使工具识别简单，
但序列头本身很长（约 90 个语法元素）。

元素名对齐 ffmpeg CBS 以便 SC-301 自动比对。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.av1.bitreader import Av1BitReader
from video_analyzer.syntax.av1.tree import Av1TreeBuilder

# seq_profile（§6.4.1）
PROFILE_NAMES: dict[int, str] = {
    0: "Main (0)",
    1: "High (1)",
    2: "Professional (2)",
}

SELECT_SCREEN_CONTENT_TOOLS = 2
SELECT_INTEGER_MV = 2


@dataclass(frozen=True)
class SequenceHeader:
    """AV1 序列头的关键字段。"""

    seq_profile: int
    still_picture: int
    reduced_still_picture_header: int
    timing_info_present_flag: int
    initial_display_delay_present_flag: int
    operating_points_cnt: int
    frame_width_bits: int
    frame_height_bits: int
    max_frame_width: int
    max_frame_height: int
    frame_id_numbers_present_flag: int
    use_128x128_superblock: int
    enable_filter_intra: int
    enable_intra_edge_filter: int
    enable_interintra_compound: int
    enable_masked_compound: int
    enable_warped_motion: int
    enable_dual_filter: int
    enable_order_hint: int
    enable_jnt_comp: int
    enable_ref_frame_mvs: int
    seq_choose_screen_content_tools: int
    seq_force_screen_content_tools: int
    seq_force_integer_mv: int
    order_hint_bits: int
    enable_superres: int
    enable_cdef: int
    enable_restoration: int
    high_bitdepth: int
    twelve_bit: int
    mono_chrome: int
    subsampling_x: int
    subsampling_y: int
    separate_uv_delta_q: int
    film_grain_params_present: int
    root: SyntaxNode

    # ------------------------------------------------------ 推导量

    @property
    def profile_name(self) -> str:
        return PROFILE_NAMES.get(self.seq_profile, f"未知 ({self.seq_profile})")

    @property
    def superblock_size(self) -> int:
        """超级块边长 —— AV1 特有（H.264 宏块固定 16，HEVC CTU 16–64）。"""
        return 128 if self.use_128x128_superblock else 64

    @property
    def bit_depth(self) -> int:
        if self.seq_profile == 2 and self.high_bitdepth:
            return 12 if self.twelve_bit else 10
        return 10 if self.high_bitdepth else 8

    @property
    def chroma_format(self) -> str:
        if self.mono_chrome:
            return "单色 (4:0:0)"
        if self.subsampling_x and self.subsampling_y:
            return "4:2:0"
        if self.subsampling_x and not self.subsampling_y:
            return "4:2:2"
        return "4:4:4"

    @property
    def width(self) -> int:
        return self.max_frame_width

    @property
    def height(self) -> int:
        return self.max_frame_height

    @property
    def superblock_cols(self) -> int:
        sb = self.superblock_size
        return (self.width + sb - 1) // sb

    @property
    def superblock_rows(self) -> int:
        sb = self.superblock_size
        return (self.height + sb - 1) // sb

    # ---------------- 与 H.26x SPS 对齐的鸭子接口 ----------------
    #
    # core/session 的 _dimensions/_pix_fmt 用这些字段决定解码参数。
    # 在此适配而非改 core —— 守住 SC-204 的 core/ 零改动。

    @property
    def chroma_format_idc(self) -> int:
        """映射到 H.26x 的 chroma_format_idc 取值（0=单色 1=420 2=422 3=444）。"""
        if self.mono_chrome:
            return 0
        if self.subsampling_x and self.subsampling_y:
            return 1
        if self.subsampling_x and not self.subsampling_y:
            return 2
        return 3

    @property
    def bit_depth_luma(self) -> int:
        return self.bit_depth

    @property
    def bit_depth_chroma(self) -> int:
        return self.bit_depth


def parse_sequence_header(payload: bytes, base_bit_offset: int) -> SequenceHeader:
    """解析序列头 OBU 载荷（§5.5.1）。

    元素名与顺序对齐 ffmpeg CBS 以便 SC-301 逐元素比对。
    """
    reader = Av1BitReader(payload)
    tb = Av1TreeBuilder(reader, base_bit_offset)

    with tb.structure("sequence_header_obu"):
        seq_profile = tb.f("seq_profile", 3)
        still_picture = tb.flag("still_picture")
        reduced = tb.flag("reduced_still_picture_header")

        timing_present = 0
        initial_delay_present = 0
        op_cnt = 1
        if reduced:
            tb.f("seq_level_idx[0]", 5)
        else:
            timing_present = tb.flag("timing_info_present_flag")
            decoder_model_present = 0
            if timing_present:
                _parse_timing_info(tb)
                decoder_model_present = tb.flag("decoder_model_info_present_flag")
                if decoder_model_present:
                    _parse_decoder_model_info(tb)
            initial_delay_present = tb.flag(
                "initial_display_delay_present_flag"
            )
            op_cnt = tb.f("operating_points_cnt_minus_1", 5) + 1
            for i in range(op_cnt):
                tb.f(f"operating_point_idc[{i}]", 12)
                level = tb.f(f"seq_level_idx[{i}]", 5)
                if level > 7:
                    tb.flag(f"seq_tier[{i}]")
                if decoder_model_present:
                    present = tb.flag(
                        f"decoder_model_present_for_this_op[{i}]"
                    )
                    if present:
                        _parse_op_params(tb, i)
                if initial_delay_present:
                    if tb.flag(f"initial_display_delay_present_for_this_op[{i}]"):
                        tb.f(f"initial_display_delay_minus_1[{i}]", 4)

        width_bits = tb.f("frame_width_bits_minus_1", 4) + 1
        height_bits = tb.f("frame_height_bits_minus_1", 4) + 1
        max_w = tb.f("max_frame_width_minus_1", width_bits) + 1
        max_h = tb.f("max_frame_height_minus_1", height_bits) + 1

        frame_id_present = 0
        if not reduced:
            frame_id_present = tb.flag("frame_id_numbers_present_flag")
        if frame_id_present:
            tb.f("delta_frame_id_length_minus_2", 4)
            tb.f("additional_frame_id_length_minus_1", 3)

        use_128 = tb.flag("use_128x128_superblock")
        filter_intra = tb.flag("enable_filter_intra")
        intra_edge = tb.flag("enable_intra_edge_filter")

        # 以下工具开关是 AV1 的核心 —— H.264/HEVC 完全没有的一批
        interintra = masked = warped = dual_filter = 0
        order_hint = jnt_comp = ref_frame_mvs = 0
        choose_sct = force_sct = force_int_mv = 0
        order_hint_bits = 0
        if reduced:
            # 精简头默认这些工具全关（§5.5.1）
            force_sct = SELECT_SCREEN_CONTENT_TOOLS
            force_int_mv = SELECT_INTEGER_MV
        else:
            interintra = tb.flag("enable_interintra_compound")
            masked = tb.flag("enable_masked_compound")
            warped = tb.flag("enable_warped_motion")
            dual_filter = tb.flag("enable_dual_filter")
            order_hint = tb.flag("enable_order_hint")
            if order_hint:
                jnt_comp = tb.flag("enable_jnt_comp")
                ref_frame_mvs = tb.flag("enable_ref_frame_mvs")
            choose_sct = tb.flag("seq_choose_screen_content_tools")
            force_sct = (
                SELECT_SCREEN_CONTENT_TOOLS
                if choose_sct
                else tb.flag("seq_force_screen_content_tools")
            )
            if force_sct > 0:
                if tb.flag("seq_choose_integer_mv"):
                    force_int_mv = SELECT_INTEGER_MV
                else:
                    force_int_mv = tb.flag("seq_force_integer_mv")
            else:
                force_int_mv = SELECT_INTEGER_MV
            if order_hint:
                order_hint_bits = tb.f("order_hint_bits_minus_1", 3) + 1

        superres = tb.flag("enable_superres")
        cdef = tb.flag("enable_cdef")
        restoration = tb.flag("enable_restoration")

        # color_config（§5.5.2）
        cc = _parse_color_config(tb, seq_profile)

        film_grain = tb.flag("film_grain_params_present")
        tb.trailing_bits()

        tb.note("SuperblockSize", 128 if use_128 else 64)
        tb.note("BitDepth", cc["bit_depth"])

    return SequenceHeader(
        seq_profile=seq_profile,
        still_picture=still_picture,
        reduced_still_picture_header=reduced,
        timing_info_present_flag=timing_present,
        initial_display_delay_present_flag=initial_delay_present,
        operating_points_cnt=op_cnt,
        frame_width_bits=width_bits,
        frame_height_bits=height_bits,
        max_frame_width=max_w,
        max_frame_height=max_h,
        frame_id_numbers_present_flag=frame_id_present,
        use_128x128_superblock=use_128,
        enable_filter_intra=filter_intra,
        enable_intra_edge_filter=intra_edge,
        enable_interintra_compound=interintra,
        enable_masked_compound=masked,
        enable_warped_motion=warped,
        enable_dual_filter=dual_filter,
        enable_order_hint=order_hint,
        enable_jnt_comp=jnt_comp,
        enable_ref_frame_mvs=ref_frame_mvs,
        seq_choose_screen_content_tools=choose_sct,
        seq_force_screen_content_tools=force_sct,
        seq_force_integer_mv=force_int_mv,
        order_hint_bits=order_hint_bits,
        enable_superres=superres,
        enable_cdef=cdef,
        enable_restoration=restoration,
        high_bitdepth=cc["high_bitdepth"],
        twelve_bit=cc["twelve_bit"],
        mono_chrome=cc["mono_chrome"],
        subsampling_x=cc["subsampling_x"],
        subsampling_y=cc["subsampling_y"],
        separate_uv_delta_q=cc["separate_uv_delta_q"],
        film_grain_params_present=film_grain,
        root=tb.root(),
    )


# ------------------------------------------------------------ 子结构


def _parse_timing_info(tb) -> None:
    """timing_info（§5.5.3）。"""
    with tb.structure("timing_info"):
        tb.f("num_units_in_display_tick", 32)
        tb.f("time_scale", 32)
        if tb.flag("equal_picture_interval"):
            tb.uvlc("num_ticks_per_picture_minus_1")


def _parse_decoder_model_info(tb) -> None:
    """decoder_model_info（§5.5.4）。"""
    with tb.structure("decoder_model_info"):
        tb.f("buffer_delay_length_minus_1", 5)
        tb.f("num_units_in_decoding_tick", 32)
        tb.f("buffer_removal_time_length_minus_1", 5)
        tb.f("frame_presentation_time_length_minus_1", 5)


def _parse_op_params(tb, i: int) -> None:
    """operating_parameters_info（§5.5.5）。

    buffer_delay 的位宽来自 decoder_model_info 的
    buffer_delay_length_minus_1 —— 此处从已建的树里回读。
    """
    n = (tb.root().get_int("buffer_delay_length_minus_1") or 0) + 1
    with tb.structure(f"operating_parameters_info[{i}]"):
        tb.f("decoder_buffer_delay", n)
        tb.f("encoder_buffer_delay", n)
        tb.flag("low_delay_mode_flag")


def _parse_color_config(tb, seq_profile: int) -> dict:
    """color_config（§5.5.2）。"""
    with tb.structure("color_config"):
        high_bitdepth = tb.flag("high_bitdepth")
        twelve_bit = 0
        if seq_profile == 2 and high_bitdepth:
            twelve_bit = tb.flag("twelve_bit")
            bit_depth = 12 if twelve_bit else 10
        else:
            bit_depth = 10 if high_bitdepth else 8

        mono = 0
        if seq_profile != 1:
            mono = tb.flag("mono_chrome")


        if tb.flag("color_description_present_flag"):
            cp = tb.f("color_primaries", 8)
            tc = tb.f("transfer_characteristics", 8)
            mc = tb.f("matrix_coefficients", 8)
        else:
            cp, tc, mc = 2, 2, 2  # UNSPECIFIED

        sub_x = sub_y = 1
        separate_uv = 0
        if mono:
            tb.flag("color_range")
            return {
                "high_bitdepth": high_bitdepth, "twelve_bit": twelve_bit,
                "bit_depth": bit_depth, "mono_chrome": 1,
                "subsampling_x": 1, "subsampling_y": 1,
                "separate_uv_delta_q": 0,
            }

        if cp == 1 and tc == 13 and mc == 0:
            # sRGB —— 隐含 4:4:4
            sub_x = sub_y = 0
        else:
            tb.flag("color_range")
            if seq_profile == 0:
                sub_x = sub_y = 1        # 4:2:0
            elif seq_profile == 1:
                sub_x = sub_y = 0        # 4:4:4
            else:
                if bit_depth == 12:
                    sub_x = tb.flag("subsampling_x")
                    sub_y = tb.flag("subsampling_y") if sub_x else 0
                else:
                    sub_x, sub_y = 1, 0  # 4:2:2
            if sub_x and sub_y:
                tb.f("chroma_sample_position", 2)
        separate_uv = tb.flag("separate_uv_delta_q")

        return {
            "high_bitdepth": high_bitdepth, "twelve_bit": twelve_bit,
            "bit_depth": bit_depth, "mono_chrome": mono,
            "subsampling_x": sub_x, "subsampling_y": sub_y,
            "separate_uv_delta_q": separate_uv,
        }
