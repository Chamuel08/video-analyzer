"""profile_tier_level 解析（HEVC §7.3.3）。

VPS 与 SPS 共用，故独立成文件 —— 与 v0.1 把 scaling_list 独立出来同理。
"""

from __future__ import annotations

from video_analyzer.syntax.tree import TreeBuilder

PROFILE_NAMES: dict[int, str] = {
    1: "Main",
    2: "Main 10",
    3: "Main Still Picture",
    4: "格式范围扩展 (RExt)",
    5: "高吞吐 (High Throughput)",
    6: "多视点 (Multiview Main)",
    7: "可伸缩 (Scalable Main)",
    8: "3D Main",
    9: "屏幕内容编码 (SCC)",
    10: "可伸缩 RExt",
    11: "高吞吐 SCC",
}


def profile_name(idc: int) -> str:
    return PROFILE_NAMES.get(idc, f"未知 ({idc})")


def parse_profile_tier_level(
    tb: TreeBuilder, *, max_sub_layers_minus1: int, profile_present: bool = True
) -> tuple[int, int, int]:
    """解析 profile_tier_level。

    :param profile_present: VPS 的子层可能省略 profile 部分
    :return: (general_profile_space, general_tier_flag, general_profile_idc)
    """
    with tb.structure("profile_tier_level"):
        profile_space = tier = profile_idc = 0
        if profile_present:
            profile_space = tb.u("general_profile_space", 2)
            tier = tb.flag("general_tier_flag")
            profile_idc = tb.u("general_profile_idc", 5)
            for i in range(32):
                tb.flag(f"general_profile_compatibility_flag[{i}]")
            tb.flag("general_progressive_source_flag")
            tb.flag("general_interlaced_source_flag")
            tb.flag("general_non_packed_constraint_flag")
            tb.flag("general_frame_only_constraint_flag")
            # 43 位约束标志区。标准按 profile_idc 分支定义不同含义
            # （§7.3.3 的 general_max_12bit_constraint_flag 等），
            # 但对 Main/Main10 就是保留位。元素名与拆分方式对齐 ffmpeg CBS
            # 以便 SC-201 自动比对：7 位保留 + 1 位 one_picture_only + 35 位保留。
            tb.u("general_reserved_zero_7bits", 7)
            tb.flag("general_one_picture_only_constraint_flag")
            # 35 位跨越 u(n) 的舒适范围，分两段读但语义是一个字段
            tb.u("general_reserved_zero_35bits", 24)
            tb.u("general_reserved_zero_35bits", 11)
            tb.flag("general_inbld_flag")

        tb.u("general_level_idc", 8)

        sub_layer_profile_present = []
        sub_layer_level_present = []
        for i in range(max_sub_layers_minus1):
            sub_layer_profile_present.append(
                tb.flag(f"sub_layer_profile_present_flag[{i}]")
            )
            sub_layer_level_present.append(
                tb.flag(f"sub_layer_level_present_flag[{i}]")
            )

        if max_sub_layers_minus1 > 0:
            # 对齐到 8 的倍数（§7.3.3）
            for i in range(max_sub_layers_minus1, 8):
                tb.u(f"reserved_zero_2bits[{i}]", 2)

        for i in range(max_sub_layers_minus1):
            if sub_layer_profile_present[i]:
                tb.u(f"sub_layer_profile_space[{i}]", 2)
                tb.flag(f"sub_layer_tier_flag[{i}]")
                tb.u(f"sub_layer_profile_idc[{i}]", 5)
                for j in range(32):
                    tb.flag(f"sub_layer_profile_compatibility_flag[{i}][{j}]")
                tb.flag(f"sub_layer_progressive_source_flag[{i}]")
                tb.flag(f"sub_layer_interlaced_source_flag[{i}]")
                tb.flag(f"sub_layer_non_packed_constraint_flag[{i}]")
                tb.flag(f"sub_layer_frame_only_constraint_flag[{i}]")
                tb.u(f"sub_layer_reserved_zero_43bits_hi[{i}]", 22)
                tb.u(f"sub_layer_reserved_zero_43bits_lo[{i}]", 21)
                tb.flag(f"sub_layer_inbld_flag_or_reserved[{i}]")
            if sub_layer_level_present[i]:
                tb.u(f"sub_layer_level_idc[{i}]", 8)

        return profile_space, tier, profile_idc
