"""HEVC 图像顺序计数（§8.3.1）。

比 H.264 简单 —— 只有一种 POC 推导方式（无 pic_order_cnt_type 之分），
但 IRAP 的重置规则不同：

* **IDR** —— POC 直接为 0（不读 slice_pic_order_cnt_lsb）
* **BLA** —— PicOrderCntMsb 归零
* **CRA** —— 不重置（可作为流中间的随机接入点而不打断 POC 连续性）

这是 HEVC 相对 H.264 的一个实质差异：CRA 允许「开放式 GOP 随机接入」。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.syntax.hevc.slice_header import (
    BLA_TYPES,
    CRA_TYPE,
    IDR_TYPES,
    SliceHeader,
)
from video_analyzer.syntax.hevc.sps import Sps


@dataclass
class HevcPocState:
    """跨帧的 POC 状态。"""

    prev_poc_msb: int = 0
    prev_poc_lsb: int = 0

    def reset(self) -> None:
        self.prev_poc_msb = 0
        self.prev_poc_lsb = 0


def compute_poc(
    header: SliceHeader,
    sps: Sps,
    state: HevcPocState,
    *,
    nal_type: int,
) -> int:
    """计算 PicOrderCntVal（§8.3.1）并更新 state。"""
    # IDR：POC 恒为 0，且不携带 lsb 字段
    if nal_type in IDR_TYPES:
        state.reset()
        return 0

    lsb = header.slice_pic_order_cnt_lsb
    if lsb is None:
        # 依赖 slice 或解析不全 —— 不猜（章程 I.1）
        return 0

    max_lsb = 1 << sps.log2_max_pic_order_cnt_lsb

    # BLA 重置 msb；CRA 不重置（HEVC 特有的开放式随机接入）
    if nal_type in BLA_TYPES:
        prev_msb = prev_lsb = 0
    else:
        prev_msb, prev_lsb = state.prev_poc_msb, state.prev_poc_lsb

    half = max_lsb // 2
    if lsb < prev_lsb and (prev_lsb - lsb) >= half:
        msb = prev_msb + max_lsb
    elif lsb > prev_lsb and (lsb - prev_lsb) > half:
        msb = prev_msb - max_lsb
    else:
        msb = prev_msb

    poc = msb + lsb
    state.prev_poc_msb = msb
    state.prev_poc_lsb = lsb
    return poc


def is_irap(nal_type: int) -> bool:
    return 16 <= nal_type <= 23


def is_idr(nal_type: int) -> bool:
    return nal_type in IDR_TYPES


def is_cra(nal_type: int) -> bool:
    return nal_type == CRA_TYPE
