"""VVC profile_tier_level 解析（§7.3.3.1）。

元素名与 ffmpeg CBS 对齐 —— SC-401（与 trace_headers 零差异）的前提。
"""

from __future__ import annotations

from dataclasses import dataclass

PROFILE_NAMES_ZH: dict[int, str] = {
    1: "Main 10",
    17: "Main 10 4:4:4",
    33: "Main 10 Still Picture",
    49: "Main 10 4:4:4 Still Picture",
}


def profile_name_zh(profile_idc: int) -> str:
    return PROFILE_NAMES_ZH.get(profile_idc, f"未知 (profile_idc={profile_idc})")


@dataclass(frozen=True)
class ProfileTierLevel:
    general_profile_idc: int
    general_tier_flag: int
    general_level_idc: int
    ptl_frame_only_constraint_flag: int
    ptl_multilayer_enabled_flag: int
    gci_present_flag: int
    ptl_num_sub_profiles: int

    @property
    def profile_zh(self) -> str:
        return profile_name_zh(self.general_profile_idc)

    @property
    def tier_zh(self) -> str:
        return "High" if self.general_tier_flag else "Main"

    @property
    def level_zh(self) -> str:
        """general_level_idc → 可读等级号（VVC 的编码是 level*16）。"""
        major, minor = divmod(self.general_level_idc, 16)
        return f"{major}.{minor}" if minor else f"{major}.0"


def parse_profile_tier_level(
    tb, *, profile_tier_present: bool, max_sublayers_minus1: int
) -> ProfileTierLevel:
    """解析 profile_tier_level。

    :param profile_tier_present: 对应规范的 profileTierPresentFlag ——
        SPS 里为 1，VPS 的部分调用处为 0（此时无 profile/tier 字段）。

    **GCI（通用约束信息）不逐字段解**：它有 70+ 个约束标志，
    对本工具的用途（工具识别与语法展示）价值低，而实现成本高。
    此处按 `gci_present_flag` 跳过并对齐字节 —— 与 ffmpeg CBS 的
    行为一致（trace 显示 gci_alignment_zero_bit 若干个）。
    """
    with tb.structure("profile_tier_level"):
        profile_idc = tier = level = 0
        frame_only = multilayer = 0
        if profile_tier_present:
            profile_idc = tb.f("general_profile_idc", 7)
            tier = tb.flag("general_tier_flag")
        level = tb.f("general_level_idc", 8)
        frame_only = tb.flag("ptl_frame_only_constraint_flag")
        multilayer = tb.flag("ptl_multilayer_enabled_flag")

        gci_present = 0
        if profile_tier_present:
            gci_present = tb.flag("gci_present_flag")
            if gci_present:
                # GCI 的 71 位约束标志 + 对齐位；整体跳过（见 docstring）
                for _ in range(71):
                    tb.flag("gci_reserved_bit")
            while not tb.reader.is_byte_aligned():
                tb.flag("gci_alignment_zero_bit")

        # 各子层的 level 存在标志，按规范从高到低
        present = []
        for i in range(max_sublayers_minus1 - 1, -1, -1):
            present.append((i, tb.flag(f"ptl_sublayer_level_present_flag[{i}]")))
        while not tb.reader.is_byte_aligned():
            tb.flag("ptl_reserved_zero_bit")
        for i, flag in present:
            if flag:
                tb.f(f"sublayer_level_idc[{i}]", 8)

        num_sub_profiles = 0
        if profile_tier_present:
            num_sub_profiles = tb.f("ptl_num_sub_profiles", 8)
            for i in range(num_sub_profiles):
                tb.f(f"general_sub_profile_idc[{i}]", 32)

    return ProfileTierLevel(
        general_profile_idc=profile_idc,
        general_tier_flag=tier,
        general_level_idc=level,
        ptl_frame_only_constraint_flag=frame_only,
        ptl_multilayer_enabled_flag=multilayer,
        gci_present_flag=gci_present,
        ptl_num_sub_profiles=num_sub_profiles,
    )
