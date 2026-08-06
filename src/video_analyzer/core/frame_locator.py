"""随机访问定位（T062、FR-019、SC-003）。

跳转到任意帧的策略：回溯最近 IDR，从那里批量解码到目标帧。
批量而非单帧是为了摊薄进程启动开销（plan 风险表）。
"""

from __future__ import annotations

from dataclasses import dataclass

from video_analyzer.core.index_builder import StreamIndex

DEFAULT_BATCH = 16
"""一次解码多少帧。太小则进程开销占比高，太大则首帧延迟变长。

16 帧在 1080p 下约 24MB，可接受；且覆盖典型 GOP 的一半。
"""

MAX_BATCH_BYTES = 256 * 1024 * 1024
"""单批解码的字节上限 —— UHD 下 16 帧就有 200MB，须按分辨率收缩。"""


@dataclass(frozen=True)
class DecodePlan:
    """解码计划：从 start 开始连续解 count 帧，目标是 target。"""

    start_frame: int
    count: int
    target_frame: int

    @property
    def frames(self) -> range:
        return range(self.start_frame, self.start_frame + self.count)

    @property
    def is_random_access(self) -> bool:
        """是否需要从 IDR 回溯（而非顺序继续）。"""
        return self.start_frame < self.target_frame


def plan_decode(
    index: StreamIndex,
    target_decode_order: int,
    *,
    cached_frames: set[int] | None = None,
    batch: int = DEFAULT_BATCH,
    frame_bytes: int | None = None,
) -> DecodePlan | None:
    """为跳转到 target 制定解码计划。

    :param cached_frames: 已缓存的帧号 —— 若目标已缓存返回 None
    :param frame_bytes: 单帧字节数，用于按 MAX_BATCH_BYTES 收缩批量
    """
    if not (0 <= target_decode_order < index.frame_count):
        return None
    cached_frames = cached_frames or set()
    if target_decode_order in cached_frames:
        return None

    # 按内存上限收缩批量
    if frame_bytes and frame_bytes > 0:
        batch = max(1, min(batch, MAX_BATCH_BYTES // frame_bytes))

    idr = index.nearest_idr_at_or_before(target_decode_order)

    # 若从 IDR 到目标之间的帧已连续缓存，可从缓存边界继续
    start = idr
    probe = target_decode_order
    while probe > idr and (probe - 1) in cached_frames:
        probe -= 1
    if probe > idr:
        start = probe

    # 目标之后多解几帧供顺序浏览预取，但不越过流尾
    count = min(
        max(batch, target_decode_order - start + 1),
        index.frame_count - start,
    )
    return DecodePlan(start_frame=start, count=count, target_frame=target_decode_order)


def gop_of(index: StreamIndex, decode_order: int) -> tuple[int, int]:
    """该帧所属 GOP 的 [起始, 结束) 解码序号区间。"""
    idrs = list(index.idr_positions)
    if not idrs:
        return (0, index.frame_count)
    start = index.nearest_idr_at_or_before(decode_order)
    later = [p for p in idrs if p > start]
    end = later[0] if later else index.frame_count
    return (start, end)


def is_same_gop(index: StreamIndex, a: int, b: int) -> bool:
    """两帧是否同 GOP —— 同 GOP 内跳转应命中缓存（SC-003 的 0.5s 目标）。"""
    return gop_of(index, a) == gop_of(index, b)
