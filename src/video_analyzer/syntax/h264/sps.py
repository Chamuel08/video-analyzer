"""SPS 解析（T040、H.264 §7.3.2.1）。

元素名与标准原文完全一致 —— 这是 SC-004（与 trace_headers 逐元素比对）
能自动化的前提，也是章程 VIII 的要求（术语不翻译）。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, Rbsp, extract_rbsp
from video_analyzer.syntax.h264.scaling_list import parse_scaling_matrices
from video_analyzer.syntax.h264.vui import parse_vui
from video_analyzer.syntax.tree import TreeBuilder

# profile_idc 取值 → 是否含 chroma_format_idc 等 High 系字段（§7.3.2.1）
HIGH_PROFILES = frozenset({100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135})

PROFILE_NAMES: dict[int, str] = {
    66: "Baseline",
    77: "Main",
    88: "Extended",
    100: "High",
    110: "High 10",
    122: "High 4:2:2",
    244: "High 4:4:4 Predictive",
    44: "CAVLC 4:4:4 Intra",
    83: "Scalable Baseline",
    86: "Scalable High",
    118: "Multiview High",
    128: "Stereo High",
    134: "MFC High",
    138: "Multiview Depth High",
    139: "Enhanced Multiview Depth High",
}

CHROMA_FORMAT_NAMES: dict[int, str] = {
    0: "单色 (4:0:0)",
    1: "4:2:0",
    2: "4:2:2",
    3: "4:4:4",
}


@dataclass(frozen=True)
class Sps:
    """SPS 的关键字段。完整语法树在 ``root`` 里。

    这里只提取后续阶段（索引、slice header 解析、工具识别）真正需要的字段，
    避免把整棵树的访问散落各处。
    """

    seq_parameter_set_id: int
    profile_idc: int
    level_idc: int
    chroma_format_idc: int
    separate_colour_plane_flag: int
    bit_depth_luma: int
    bit_depth_chroma: int
    log2_max_frame_num: int
    pic_order_cnt_type: int
    log2_max_pic_order_cnt_lsb: int
    delta_pic_order_always_zero_flag: int
    max_num_ref_frames: int
    gaps_in_frame_num_value_allowed_flag: int
    pic_width_in_mbs: int
    pic_height_in_map_units: int
    frame_mbs_only_flag: int
    mb_adaptive_frame_field_flag: int
    direct_8x8_inference_flag: int
    seq_scaling_matrix_present_flag: int
    vui_parameters_present_flag: int
    root: SyntaxNode

    @property
    def width(self) -> int:
        return self.pic_width_in_mbs * 16

    @property
    def height(self) -> int:
        """帧高。场编码时 pic_height_in_map_units 是场高，须乘 2。"""
        return (2 - self.frame_mbs_only_flag) * self.pic_height_in_map_units * 16

    @property
    def height_in_mbs(self) -> int:
        return (2 - self.frame_mbs_only_flag) * self.pic_height_in_map_units

    @property
    def profile_name(self) -> str:
        return PROFILE_NAMES.get(self.profile_idc, f"未知 ({self.profile_idc})")

    @property
    def chroma_format_name(self) -> str:
        return CHROMA_FORMAT_NAMES.get(self.chroma_format_idc, "未知")

    @property
    def level_display(self) -> str:
        """level_idc 30 → "3.0"。level 1b 需 constraint_set3 判定，此处不区分。"""
        return f"{self.level_idc // 10}.{self.level_idc % 10}"

    @property
    def is_field_coding_possible(self) -> bool:
        """MBAFF 或 PAFF —— v0.1 不支持其逐块叠加（见 spec Assumptions）。"""
        return self.frame_mbs_only_flag == 0

    @property
    def mb_count(self) -> int:
        return self.pic_width_in_mbs * self.height_in_mbs


def parse_sps(rbsp_body: bytes, base_bit_offset: int) -> Sps:
    """解析 SPS RBSP（不含 NAL 头字节）。

    :param rbsp_body: NAL 头之后的原始字节（EPB 未去除）
    :param base_bit_offset: 该字节序列在 ES 中的起始绝对比特偏移
    """
    rbsp = extract_rbsp(rbsp_body)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    with tb.structure("seq_parameter_set_data"):
        profile_idc = tb.u("profile_idc", 8)
        tb.flag("constraint_set0_flag")
        tb.flag("constraint_set1_flag")
        tb.flag("constraint_set2_flag")
        tb.flag("constraint_set3_flag")
        tb.flag("constraint_set4_flag")
        tb.flag("constraint_set5_flag")
        tb.u("reserved_zero_2bits", 2)
        level_idc = tb.u("level_idc", 8)
        sps_id = tb.ue("seq_parameter_set_id")

        chroma_format_idc = 1
        separate_colour_plane_flag = 0
        bit_depth_luma_minus8 = 0
        bit_depth_chroma_minus8 = 0
        seq_scaling_matrix_present_flag = 0

        if profile_idc in HIGH_PROFILES:
            chroma_format_idc = tb.ue("chroma_format_idc")
            if chroma_format_idc == 3:
                separate_colour_plane_flag = tb.flag("separate_colour_plane_flag")
            bit_depth_luma_minus8 = tb.ue("bit_depth_luma_minus8")
            bit_depth_chroma_minus8 = tb.ue("bit_depth_chroma_minus8")
            tb.flag("qpprime_y_zero_transform_bypass_flag")
            seq_scaling_matrix_present_flag = tb.flag("seq_scaling_matrix_present_flag")
            if seq_scaling_matrix_present_flag:
                parse_scaling_matrices(
                    tb,
                    chroma_format_idc=chroma_format_idc,
                    count_8x8=6 if chroma_format_idc == 3 else 2,
                    prefix="seq_",
                )

        log2_max_frame_num_minus4 = tb.ue("log2_max_frame_num_minus4")
        pic_order_cnt_type = tb.ue("pic_order_cnt_type")

        log2_max_poc_lsb_minus4 = 0
        delta_pic_order_always_zero_flag = 0
        if pic_order_cnt_type == 0:
            log2_max_poc_lsb_minus4 = tb.ue("log2_max_pic_order_cnt_lsb_minus4")
        elif pic_order_cnt_type == 1:
            delta_pic_order_always_zero_flag = tb.flag(
                "delta_pic_order_always_zero_flag"
            )
            tb.se("offset_for_non_ref_pic")
            tb.se("offset_for_top_to_bottom_field")
            num_ref_frames_in_cycle = tb.ue(
                "num_ref_frames_in_pic_order_cnt_cycle"
            )
            for i in range(num_ref_frames_in_cycle):
                tb.se(f"offset_for_ref_frame[{i}]")

        max_num_ref_frames = tb.ue("max_num_ref_frames")
        # 标准原文是 gaps_in_frame_num_value_allowed_flag，但 ffmpeg CBS
        # 用的是不含 _value_ 的写法。取后者以便 SC-004 自动比对 ——
        # 两者指同一元素，工具间一致性比咬文嚼字更有用。
        gaps_allowed = tb.flag("gaps_in_frame_num_allowed_flag")
        pic_width_in_mbs_minus1 = tb.ue("pic_width_in_mbs_minus1")
        pic_height_in_map_units_minus1 = tb.ue("pic_height_in_map_units_minus1")
        frame_mbs_only_flag = tb.flag("frame_mbs_only_flag")
        mb_adaptive_frame_field_flag = 0
        if not frame_mbs_only_flag:
            mb_adaptive_frame_field_flag = tb.flag("mb_adaptive_frame_field_flag")
        direct_8x8_inference_flag = tb.flag("direct_8x8_inference_flag")

        frame_cropping_flag = tb.flag("frame_cropping_flag")
        if frame_cropping_flag:
            tb.ue("frame_crop_left_offset")
            tb.ue("frame_crop_right_offset")
            tb.ue("frame_crop_top_offset")
            tb.ue("frame_crop_bottom_offset")

        vui_present = tb.flag("vui_parameters_present_flag")
        if vui_present:
            parse_vui(tb)

        # RBSP 尾部（stop bit + 对齐零位）。解析它有两个作用：
        # 语法树完整（用户能看到 NAL 到哪结束），
        # 以及验证前面读的位数正确 —— 位数错了 stop bit 就对不上。
        tb.rbsp_trailing_bits()

        # 推导值 —— 对用户有意义但不占比特
        tb.note("PicWidthInMbs", pic_width_in_mbs_minus1 + 1)
        tb.note("FrameHeightInMbs", (2 - frame_mbs_only_flag) * (pic_height_in_map_units_minus1 + 1))

    return Sps(
        seq_parameter_set_id=sps_id,
        profile_idc=profile_idc,
        level_idc=level_idc,
        # 保留码流原值。separate_colour_plane_flag=1 时解码语义上按单色处理
        # 三个平面，但那是推导量（ChromaArrayType），不是这个语法元素的值 ——
        # 章程 I：展示码流实际写了什么，不展示我们的解读
        chroma_format_idc=chroma_format_idc,
        separate_colour_plane_flag=separate_colour_plane_flag,
        bit_depth_luma=bit_depth_luma_minus8 + 8,
        bit_depth_chroma=bit_depth_chroma_minus8 + 8,
        log2_max_frame_num=log2_max_frame_num_minus4 + 4,
        pic_order_cnt_type=pic_order_cnt_type,
        log2_max_pic_order_cnt_lsb=log2_max_poc_lsb_minus4 + 4,
        delta_pic_order_always_zero_flag=delta_pic_order_always_zero_flag,
        max_num_ref_frames=max_num_ref_frames,
        gaps_in_frame_num_value_allowed_flag=gaps_allowed,
        pic_width_in_mbs=pic_width_in_mbs_minus1 + 1,
        pic_height_in_map_units=pic_height_in_map_units_minus1 + 1,
        frame_mbs_only_flag=frame_mbs_only_flag,
        mb_adaptive_frame_field_flag=mb_adaptive_frame_field_flag,
        direct_8x8_inference_flag=direct_8x8_inference_flag,
        seq_scaling_matrix_present_flag=seq_scaling_matrix_present_flag,
        vui_parameters_present_flag=vui_present,
        root=tb.root(),
    )
