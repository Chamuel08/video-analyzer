"""HEVC VPS 解析（§7.3.2.1）。

VPS 是 HEVC 相对 H.264 新增的第三级参数集 —— 主要用于多层扩展
（SHVC/MV-HEVC）。单层流里它的信息量不大，但必须正确解析
才能定位后续 NAL。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.models.syntax import SyntaxNode
from video_analyzer.syntax.bitreader import BitReader, extract_rbsp
from video_analyzer.syntax.hevc.ptl import parse_profile_tier_level
from video_analyzer.syntax.hevc.vui import parse_hrd_parameters
from video_analyzer.syntax.tree import TreeBuilder


@dataclass(frozen=True)
class Vps:
    vps_video_parameter_set_id: int
    vps_max_layers: int
    vps_max_sub_layers: int
    vps_temporal_id_nesting_flag: int
    general_profile_idc: int
    general_level_idc: int
    root: SyntaxNode


def parse_vps(rbsp_body: bytes, base_bit_offset: int) -> Vps:
    """解析 VPS RBSP（不含两字节 NAL 头）。"""
    rbsp = extract_rbsp(rbsp_body)
    reader = BitReader(rbsp.data)
    tb = TreeBuilder(reader, rbsp, base_bit_offset)

    with tb.structure("video_parameter_set_rbsp"):
        vps_id = tb.u("vps_video_parameter_set_id", 4)
        tb.flag("vps_base_layer_internal_flag")
        tb.flag("vps_base_layer_available_flag")
        max_layers_minus1 = tb.u("vps_max_layers_minus1", 6)
        max_sub_layers_minus1 = tb.u("vps_max_sub_layers_minus1", 3)
        nesting = tb.flag("vps_temporal_id_nesting_flag")
        tb.u("vps_reserved_0xffff_16bits", 16)

        _space, _tier, profile_idc = parse_profile_tier_level(
            tb, max_sub_layers_minus1=max_sub_layers_minus1
        )
        level_idc = tb.root().get_int("general_level_idc") or 0

        sub_layer_ordering = tb.flag("vps_sub_layer_ordering_info_present_flag")
        start = 0 if sub_layer_ordering else max_sub_layers_minus1
        for i in range(start, max_sub_layers_minus1 + 1):
            tb.ue(f"vps_max_dec_pic_buffering_minus1[{i}]")
            tb.ue(f"vps_max_num_reorder_pics[{i}]")
            tb.ue(f"vps_max_latency_increase_plus1[{i}]")

        max_layer_id = tb.u("vps_max_layer_id", 6)
        num_layer_sets_minus1 = tb.ue("vps_num_layer_sets_minus1")
        for i in range(1, num_layer_sets_minus1 + 1):
            for j in range(max_layer_id + 1):
                tb.flag(f"layer_id_included_flag[{i}][{j}]")

        if tb.flag("vps_timing_info_present_flag"):
            tb.u("vps_num_units_in_tick", 32)
            tb.u("vps_time_scale", 32)
            if tb.flag("vps_poc_proportional_to_timing_flag"):
                tb.ue("vps_num_ticks_poc_diff_one_minus1")
            num_hrd = tb.ue("vps_num_hrd_parameters")
            for i in range(num_hrd):
                tb.ue(f"hrd_layer_set_idx[{i}]")
                common_inf = 1
                if i > 0:
                    common_inf = tb.flag(f"cprms_present_flag[{i}]")
                parse_hrd_parameters(
                    tb,
                    common_inf_present=bool(common_inf),
                    max_sub_layers_minus1=max_sub_layers_minus1,
                )

        if tb.flag("vps_extension_flag"):
            # 多层扩展 —— v0.2 不支持（见 spec 待明确项），
            # 剩余比特作为原始数据保留，不猜其结构（章程 I.1）
            remaining = tb.reader.remaining
            if remaining > 8:
                tb.raw_bytes("vps_extension_data", remaining // 8)

        try:
            tb.rbsp_trailing_bits()
        except Exception:  # noqa: BLE001
            pass

    return Vps(
        vps_video_parameter_set_id=vps_id,
        vps_max_layers=max_layers_minus1 + 1,
        vps_max_sub_layers=max_sub_layers_minus1 + 1,
        vps_temporal_id_nesting_flag=nesting,
        general_profile_idc=profile_idc,
        general_level_idc=level_idc,
        root=tb.root(),
    )
