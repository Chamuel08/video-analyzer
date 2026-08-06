"""H.264 图像顺序计数（§8.2.1）。

三种 POC 类型全部实现。POC 决定显示顺序 —— 含 B 帧的流解码顺序
与显示顺序不同，算错会让缩略图条与「按显示顺序浏览」全乱。

**放在 syntax/ 而非 core/**：POC 推导是标准特有的语法语义
（HEVC 只有一种类型且 IRAP 重置规则不同，见 syntax/hevc/poc.py），
core/ 通过 syntax/registry 分派，不直接依赖任一标准（章程 II）。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.syntax.h264.slice_header import SliceHeader
from video_analyzer.syntax.h264.sps import Sps


@dataclass
class PocState:
    """POC 计算的跨帧状态（§8.2.1.1–8.2.1.3）。"""

    prev_pic_order_cnt_msb: int = 0
    prev_pic_order_cnt_lsb: int = 0
    prev_frame_num: int = 0
    prev_frame_num_offset: int = 0
    """type 1/2 用。"""

    def reset_at_idr(self) -> None:
        self.prev_pic_order_cnt_msb = 0
        self.prev_pic_order_cnt_lsb = 0
        self.prev_frame_num = 0
        self.prev_frame_num_offset = 0


def compute_poc(
    header: SliceHeader,
    sps: Sps,
    state: PocState,
    *,
    is_idr: bool,
    nal_ref_idc: int,
    has_mmco5: bool = False,
) -> int:
    """计算该图像的 POC 并更新 state。

    :param has_mmco5: 是否含 memory_management_control_operation == 5
        （该操作会重置 POC 基准；v0.1 简化为不追踪具体 MMCO 值）
    """
    if sps.pic_order_cnt_type == 0:
        return _poc_type0(header, sps, state, is_idr=is_idr, nal_ref_idc=nal_ref_idc)
    if sps.pic_order_cnt_type == 1:
        return _poc_type1(header, sps, state, is_idr=is_idr, nal_ref_idc=nal_ref_idc)
    return _poc_type2(header, sps, state, is_idr=is_idr, nal_ref_idc=nal_ref_idc)


def _poc_type0(
    header: SliceHeader,
    sps: Sps,
    state: PocState,
    *,
    is_idr: bool,
    nal_ref_idc: int,
) -> int:
    """§8.2.1.1。用 lsb 的环绕检测推导 msb。"""
    max_lsb = 1 << sps.log2_max_pic_order_cnt_lsb
    lsb = header.pic_order_cnt_lsb or 0

    if is_idr:
        prev_msb = 0
        prev_lsb = 0
    else:
        prev_msb = state.prev_pic_order_cnt_msb
        prev_lsb = state.prev_pic_order_cnt_lsb

    # 环绕检测：lsb 突然变小说明 msb 该进位了
    if lsb < prev_lsb and (prev_lsb - lsb) >= (max_lsb // 2):
        msb = prev_msb + max_lsb
    elif lsb > prev_lsb and (lsb - prev_lsb) > (max_lsb // 2):
        msb = prev_msb - max_lsb
    else:
        msb = prev_msb

    top_poc = msb + lsb

    # 只有参考图像才更新状态（§8.2.1.1 末段）
    if nal_ref_idc != 0:
        state.prev_pic_order_cnt_msb = msb
        state.prev_pic_order_cnt_lsb = lsb

    if header.field_pic_flag and header.bottom_field_flag:
        # 底场的 POC
        return top_poc + (header.delta_pic_order_cnt_bottom or 0)
    return top_poc


def _frame_num_offset(
    header: SliceHeader, sps: Sps, state: PocState, *, is_idr: bool
) -> int:
    """type 1/2 共用的 FrameNumOffset 推导。"""
    max_frame_num = 1 << sps.log2_max_frame_num
    if is_idr:
        return 0
    if state.prev_frame_num > header.frame_num:
        return state.prev_frame_num_offset + max_frame_num
    return state.prev_frame_num_offset


def _poc_type1(
    header: SliceHeader,
    sps: Sps,
    state: PocState,
    *,
    is_idr: bool,
    nal_ref_idc: int,
) -> int:
    """§8.2.1.2。

    完整实现需要 SPS 里的 offset_for_ref_frame 循环表，
    而 v0.1 的 Sps 只提取了关键字段。此处从语法树按需取回。
    """
    offset = _frame_num_offset(header, sps, state, is_idr=is_idr)
    state.prev_frame_num_offset = offset
    state.prev_frame_num = header.frame_num

    num_in_cycle = sps.root.get_int("num_ref_frames_in_pic_order_cnt_cycle") or 0
    if num_in_cycle == 0:
        return 0

    offsets = [
        sps.root.get_int(f"offset_for_ref_frame[{i}]") or 0
        for i in range(num_in_cycle)
    ]
    expected_delta = sum(offsets)

    abs_frame_num = offset + header.frame_num
    if nal_ref_idc == 0 and abs_frame_num > 0:
        abs_frame_num -= 1

    if abs_frame_num <= 0:
        return 0

    cycle_count = (abs_frame_num - 1) // num_in_cycle
    frame_in_cycle = (abs_frame_num - 1) % num_in_cycle

    expected_poc = cycle_count * expected_delta
    for i in range(frame_in_cycle + 1):
        expected_poc += offsets[i]

    if nal_ref_idc == 0:
        expected_poc += sps.root.get_int("offset_for_non_ref_pic") or 0

    delta = header.delta_pic_order_cnt[0] if header.delta_pic_order_cnt else 0
    return expected_poc + delta


def _poc_type2(
    header: SliceHeader,
    sps: Sps,
    state: PocState,
    *,
    is_idr: bool,
    nal_ref_idc: int,
) -> int:
    """§8.2.1.3。POC 直接由 frame_num 推导，解码顺序即显示顺序。"""
    offset = _frame_num_offset(header, sps, state, is_idr=is_idr)
    state.prev_frame_num_offset = offset
    state.prev_frame_num = header.frame_num

    if is_idr:
        return 0
    temp = offset + header.frame_num
    return 2 * temp - (1 if nal_ref_idc == 0 else 0)
