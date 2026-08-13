"""HEVC 逐块数据提取（libde265）。

实现与 v0.1 的 `FfmpegBlockDataProvider` 相同的协议，但形态完全不同 ——
进程内 C API 而非子进程。这是 plan「adapter 不能假定子进程形态」
那条约束的检验（v0.2 SC-206）。

**位域语义的两个陷阱**（见 research §3/§4，最容易被改错的地方）：

1. ``CB_info`` 的 ``log2CbSize == 0`` 表示「块内单元」而非「尺寸 1」——
   只有 CB 左上角那个单元携带真实尺寸
2. ``QP`` 数组则每个单元都有效（``set_QPY`` 用 ``SET_CB_BLK`` 填满整块），
   **不可套用 CB 起点过滤逻辑**
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from video_analyzer.models.cache import LruCache, block_set_sizeof
from video_analyzer.models.blocks import (
    BlockInfo,
    BlockInfoSet,
    MotionVector,
)
from video_analyzer.models.enums import (
    AvailabilityState,
    MbType,
    QpGranularity,
    SourceKind,
)

# CB_info 位域（libde265/image.h:1038 的 internals_get_CB_info）
CB_SIZE_MASK = 0x07
CB_PART_SHIFT, CB_PART_MASK = 3, 0x07
CB_PRED_SHIFT, CB_PRED_MASK = 6, 0x03
CB_PCM_BIT = 1 << 8
CB_BYPASS_BIT = 1 << 9

# PredMode（libde265 的 enum PredMode）
PRED_INTRA, PRED_INTER, PRED_SKIP = 0, 1, 2

# PartMode（HEVC §7.4.9.5）
PART_NAMES = {
    0: "2Nx2N",
    1: "2NxN",
    2: "Nx2N",
    3: "NxN",
    4: "2NxnU",
    5: "2NxnD",
    6: "nLx2N",
    7: "nRx2N",
}

MAX_DECODE_ITERATIONS = 8192
"""解码轮询上限 —— 防止损坏流导致死循环。"""

EMPTY_STREAK_LIMIT = 32
"""连续多少轮取不到图像才判定流结束。

libde265 需要预热若干轮才吐出第一张图（实测 7 轮），
故单次「无图」不能当作结束 —— 那会让扫描在预热阶段就退出。"""


@dataclass(frozen=True)
class _CodingBlock:
    """一个 CB（对应 H.264 的宏块）。"""

    x: int
    y: int
    size: int
    pred_mode: int
    part_mode: int
    pcm: bool
    bypass: bool
    qp: int | None


def _decode_cb_grid(cb_array, width_units: int, unit_size: int, qp_array):
    """把 CB_info 数组解成 CB 列表。

    只取 ``log2CbSize != 0`` 的项作为 CB 起点（见模块 docstring 陷阱 1）。
    QP 从同一位置取（陷阱 2：QP 每单元都有效，故 CB 起点处的值即该 CB 的 QP）。
    """
    blocks: list[_CodingBlock] = []
    for i, raw in enumerate(cb_array):
        log2_size = raw & CB_SIZE_MASK
        if log2_size == 0:
            continue  # 块内单元，非 CB 起点
        mx, my = i % width_units, i // width_units
        blocks.append(
            _CodingBlock(
                x=mx * unit_size,
                y=my * unit_size,
                size=1 << log2_size,
                pred_mode=(raw >> CB_PRED_SHIFT) & CB_PRED_MASK,
                part_mode=(raw >> CB_PART_SHIFT) & CB_PART_MASK,
                pcm=bool(raw & CB_PCM_BIT),
                bypass=bool(raw & CB_BYPASS_BIT),
                qp=int(qp_array[i]) if qp_array is not None else None,
            )
        )
    return blocks


def _mb_type_of(cb: _CodingBlock) -> MbType:
    """CB 的预测模式 → 本仓库的 MbType 分类。

    HEVC 的 CB 尺寸可变（8–64），而 MbType 的取值是 H.264 的
    16x16/16x8 那套。此处按**语义**映射而非按尺寸硬套：
    Intra→intra_16x16、Inter→inter_16x16、Skip→skip。
    真实尺寸在 BlockInfo.width/height 里，不丢信息。
    """
    if cb.pcm:
        return MbType.INTRA_PCM
    if cb.pred_mode == PRED_SKIP:
        return MbType.SKIP
    if cb.pred_mode == PRED_INTRA:
        return MbType.INTRA_16X16
    if cb.part_mode == 0:
        return MbType.INTER_16X16
    return MbType.INTER_8X8


class Libde265BlockDataProvider:
    """HEVC 逐块数据来源。满足 adapters.base.BlockDataProvider 协议。"""

    codec = "hevc"

    def __init__(self, es_path: Path, *, library_path: Path | None = None) -> None:
        self._path = es_path
        self._library_path = library_path
        # 有界 LRU（v0.5）：此前是无界 dict，内存随**流长度**增长。
        # 见 models/cache.py 的 block_set_sizeof。
        self._cache: LruCache[int, BlockInfoSet] = LruCache(
            max_items=16, max_bytes=384 * 1024 * 1024, sizeof=block_set_sizeof
        )
        self._scanned = False

    def get_blocks(self, es, frame_number: int) -> BlockInfoSet:
        """取指定帧的逐块信息。不可用时返回 unavailable 而非抛异常。"""
        hit = self._cache.get(frame_number)
        if hit is not None:
            return hit
        try:
            self._scan_to(frame_number)
        except Exception as exc:  # noqa: BLE001
            from video_analyzer.adapters.libde265.bindings import Libde265Error

            state = (
                AvailabilityState.UNAVAILABLE_TOOL_MISSING
                if isinstance(exc, Libde265Error)
                else AvailabilityState.UNAVAILABLE_DECODE_FAILED
            )
            message = getattr(exc, "message_zh", None) or f"逐块提取失败：{exc}"
            return BlockInfoSet.unavailable(frame_number, state, message)

        return self._cache.get(frame_number) or BlockInfoSet.unavailable(
            frame_number,
            AvailabilityState.UNAVAILABLE_NOT_LOADED,
            "该帧未产出逐块数据（可能超出流长度）",
        )

    # ------------------------------------------------------------ 内部

    def _scan_to(self, target: int) -> None:
        """顺序解码到目标帧，途中所有帧都缓存。

        libde265 是顺序解码器，没有随机访问 —— 与 v0.1 的 PyAV
        逐块提取策略一致（顺便缓存前面的帧）。
        """
        if target in self._cache:
            return
        # ⚠️ 不再用 `self._scanned` 短路（v0.5）：缓存现在是有界的，
        # 全流扫过一遍后目标帧仍可能已被淘汰 —— 那时必须重扫，
        # 否则会把「被淘汰」误报成「该帧无数据」。
        # `_scanned` 保留仅作诊断用。

        from video_analyzer.adapters.libde265 import bindings

        lib = bindings.load(self._library_path)
        dec = lib.new_decoder()
        try:
            lib.push_data(dec, self._path.read_bytes())
            lib.flush_data(dec)

            # libde265 需要若干轮预热才吐出第一张图（实测 7 轮）——
            # 故「本轮无图」**不能**当作流结束，必须靠连续空轮计数判定。
            frame_no = 0
            empty_streak = 0
            for _ in range(MAX_DECODE_ITERATIONS):
                lib.decode(dec)
                img = lib.next_picture(dec)
                if not img:
                    empty_streak += 1
                    if empty_streak >= EMPTY_STREAK_LIMIT:
                        self._scanned = True
                        break
                    continue
                empty_streak = 0
                self._cache.put(frame_no, self._extract(lib, img, frame_no))
                frame_no += 1
                if frame_no > target:
                    break
        finally:
            lib.free_decoder(dec)

    def _motion_by_cb(
        self, lib, img, coding_blocks: list[_CodingBlock]
    ) -> dict[tuple[int, int], list[MotionVector]]:
        """PB 运动信息聚合到所属 CB。

        PB 网格比 CB 细（4px vs 8px+），一个 CB 覆盖多个 PB 单元。
        同一 CB 内相同 MV 的单元合并为一个矢量 —— 否则一个 64x64 的 CB
        会产出 256 个重复箭头。
        """
        pb_w, pb_h, pb_log2 = lib.pb_layout(img)
        pb_unit = 1 << pb_log2
        ref0, ref1, x0, y0, x1, y1 = lib.pb_info(img, pb_w * pb_h)

        out: dict[tuple[int, int], list[MotionVector]] = {}
        for cb in coding_blocks:
            if cb.pred_mode == PRED_INTRA:
                continue  # 帧内 CB 无运动矢量
            seen: set[tuple[int, int, int]] = set()
            vectors: list[MotionVector] = []
            units = max(1, cb.size // pb_unit)
            for uy in range(units):
                for ux in range(units):
                    px = cb.x // pb_unit + ux
                    py = cb.y // pb_unit + uy
                    if px >= pb_w or py >= pb_h:
                        continue
                    idx = py * pb_w + px
                    for list_idx, (mvx, mvy, poc) in enumerate(
                        ((x0[idx], y0[idx], ref0[idx]), (x1[idx], y1[idx], ref1[idx]))
                    ):
                        # refPOC == -1 表示该列表未使用
                        if poc < 0:
                            continue
                        key = (list_idx, int(mvx), int(mvy))
                        if key in seen:
                            continue
                        seen.add(key)
                        vectors.append(
                            MotionVector(
                                part_x=cb.x,
                                part_y=cb.y,
                                part_w=cb.size,
                                part_h=cb.size,
                                list_idx=list_idx,
                                ref_idx=None,  # libde265 只给 POC 不给索引
                                ref_poc=int(poc),
                                mv_x=int(mvx),
                                mv_y=int(mvy),
                            )
                        )
            if vectors:
                out[(cb.x, cb.y)] = vectors
        return out

    def _slice_by_cb(
        self, lib, img, coding_blocks: list[_CodingBlock]
    ) -> dict[tuple[int, int], int]:
        """CTB 级的 slice 索引下推到 CB。"""
        ctb_w, ctb_h, ctb_log2 = lib.ctb_layout(img)
        ctb_unit = 1 << ctb_log2
        slice_idx = lib.ctb_slice_index(img, ctb_w * ctb_h)

        out: dict[tuple[int, int], int] = {}
        for cb in coding_blocks:
            cx, cy = cb.x // ctb_unit, cb.y // ctb_unit
            if cx < ctb_w and cy < ctb_h:
                out[(cb.x, cb.y)] = int(slice_idx[cy * ctb_w + cx])
        return out

    def _intra_by_cb(
        self, lib, img, coding_blocks: list[_CodingBlock]
    ) -> dict[tuple[int, int], int]:
        """帧内预测方向（仅帧内 CB 有意义）。"""
        w, h, log2 = lib.intra_dir_layout(img)
        unit = 1 << log2
        luma, _chroma = lib.intra_dir_info(img, w * h)

        out: dict[tuple[int, int], int] = {}
        for cb in coding_blocks:
            if cb.pred_mode != PRED_INTRA:
                continue
            ux, uy = cb.x // unit, cb.y // unit
            if ux < w and uy < h:
                out[(cb.x, cb.y)] = int(luma[uy * w + ux])
        return out

    def _extract(self, lib, img, frame_no: int) -> BlockInfoSet:
        """从一个 de265_image 提取全部逐块信息。"""
        cb_w, cb_h, cb_log2 = lib.cb_layout(img)
        cb_count = cb_w * cb_h
        cb_unit = 1 << cb_log2

        cb_array = lib.cb_info(img, cb_count)
        qp_array = lib.qp_info(img, cb_count)
        coding_blocks = _decode_cb_grid(cb_array, cb_w, cb_unit, qp_array)

        motion = self._motion_by_cb(lib, img, coding_blocks)
        slice_of = self._slice_by_cb(lib, img, coding_blocks)
        intra_dirs = self._intra_by_cb(lib, img, coding_blocks)

        granularity = (
            QpGranularity.BLOCK if qp_array is not None else QpGranularity.UNAVAILABLE
        )

        blocks = tuple(
            BlockInfo(
                x=cb.x,
                y=cb.y,
                width=cb.size,
                height=cb.size,
                mb_type=_mb_type_of(cb),
                qp=cb.qp,
                qp_granularity=granularity,
                intra_pred_mode=intra_dirs.get((cb.x, cb.y)),
                slice_index=slice_of.get((cb.x, cb.y)),
                is_skip=cb.pred_mode == PRED_SKIP,
                motion_vectors=tuple(motion.get((cb.x, cb.y), ())),
                source=SourceKind.LIBDE265,
            )
            for cb in coding_blocks
        )

        width, height = lib.image_size(img)
        return BlockInfoSet(
            frame_decode_order=frame_no,
            availability=AvailabilityState.AVAILABLE,
            mb_width=cb_w,
            mb_height=cb_h,
            block_size=cb_unit,
            blocks=blocks,
            source=SourceKind.LIBDE265,
        )
