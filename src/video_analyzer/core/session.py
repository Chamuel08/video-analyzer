"""分析会话 —— 状态中枢（T064）。

持有 ES、语法树、索引、缓存，向上层（CLI 与 GUI）提供按需接口。
**GUI 与 CLI 共用同一个 Session** —— 这是章程 V 的落点：
所有分析能力先在此实现，GUI 只是消费者。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from video_analyzer.adapters.ffmpeg.runner import CancelToken
from video_analyzer.models.cache import (
    LruCache,
    block_set_sizeof,
    scale_for_resolution,
    numpy_frame_sizeof,
)
from video_analyzer.core.config import Config
from video_analyzer.core.frame_locator import gop_of, plan_decode
from video_analyzer.core.index_builder import (
    IndexProgress,
    StreamIndex,
    build_index_iter,
)
from video_analyzer.models.blocks import BlockInfoSet
from video_analyzer.models.enums import AvailabilityState, OverlayKind
from video_analyzer.models.frame import DecodedFrame, FrameIndexEntry
from video_analyzer.models.stream import ElementaryStream, MediaSource, TrackInfo
from video_analyzer.models.syntax import NalUnit
from video_analyzer.models.tools import CodingToolSet


@dataclass
class AnalysisSession:
    """一次分析会话。构造后需调用 build_index 或 iter_build_index。"""

    source: MediaSource
    track: TrackInfo
    es: ElementaryStream
    config: Config = field(default_factory=Config)

    index: StreamIndex | None = None
    _tools: CodingToolSet | None = field(default=None, repr=False)
    _blocks_provider: object | None = field(default=None, repr=False)
    _frame_cache: LruCache[int, DecodedFrame] = field(init=False, repr=False)
    _block_cache: LruCache[int, BlockInfoSet] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # 上限按分辨率缩放 —— 固定上限对 UHD 不成立（见 scale_for_resolution）
        frame_bytes, block_bytes = scale_for_resolution(
            self.config.cache.max_frame_bytes,
            self.config.cache.max_block_bytes,
            width=self.track.width,
            height=self.track.height,
        )
        self._frame_cache = LruCache(
            max_items=self.config.cache.max_frames,
            max_bytes=frame_bytes,
            sizeof=numpy_frame_sizeof,
        )
        # 字节上限与 sizeof 是 v0.5 的核心修复 —— 此前只限项数，
        # 而逐块数据比像素还大（1080p 26MB vs 11.4MB），96 项能涨到 2.5GB
        self._block_cache = LruCache(
            max_items=self.config.cache.max_block_sets,
            max_bytes=block_bytes,
            sizeof=block_set_sizeof,
        )

    # ------------------------------------------------------------ 构造

    @classmethod
    def open(
        cls,
        path: Path,
        *,
        track_index: int | None = None,
        config: Config | None = None,
        es_out: Path | None = None,
        cancel: CancelToken | None = None,
    ) -> "AnalysisSession":
        """打开文件并抽取 ES（不建索引 —— 那一步可能耗时，需进度回报）。"""
        import tempfile

        from video_analyzer.demux.ffmpeg_demux import extract_es
        from video_analyzer.demux.probe import open_and_select

        source, track = open_and_select(path, track_index, cancel=cancel)
        if es_out is None:
            es_out = Path(tempfile.mkdtemp(prefix="va_")) / f"es.{track.codec}"
        es = extract_es(source, track, out_path=es_out, cancel=cancel)
        return cls(source=source, track=track, es=es, config=config or Config())

    # ------------------------------------------------------------ 索引

    def iter_build_index(
        self, *, cancel: CancelToken | None = None
    ) -> Iterator[IndexProgress]:
        """建索引并 yield 进度（FR-041）。完成后 self.index 可用。"""
        for item in build_index_iter(self.es, cancel=cancel):
            if isinstance(item, StreamIndex):
                self.index = item
            else:
                yield item

    def build_index(self, *, cancel: CancelToken | None = None) -> StreamIndex:
        for _ in self.iter_build_index(cancel=cancel):
            pass
        assert self.index is not None
        return self.index

    @property
    def frame_count(self) -> int:
        return self.index.frame_count if self.index else 0

    def require_index(self) -> StreamIndex:
        if self.index is None:
            raise RuntimeError("索引尚未建立，请先调用 build_index()")
        return self.index

    # ------------------------------------------------------------ 语法层

    @property
    def nals(self) -> list[NalUnit]:
        idx = self.require_index()
        return idx.parse_result.nals if idx.parse_result else []

    def nal(self, nal_index: int) -> NalUnit | None:
        for n in self.nals:
            if n.index == nal_index:
                return n
        return None

    def tools(self) -> CodingToolSet:
        """工具清单（惰性计算并缓存）。"""
        if self._tools is None:
            from video_analyzer.syntax import registry as syntax_registry

            idx = self.require_index()
            if idx.parse_result is None:
                return CodingToolSet(codec=self.track.codec, tools=())
            backend = syntax_registry.get(self.track.codec)
            self._tools = backend.analyze_tools(idx.parse_result)
        return self._tools

    # ------------------------------------------------------------ 帧

    def entry(self, decode_order: int) -> FrameIndexEntry | None:
        return self.require_index().entry(decode_order)

    def frame(
        self, decode_order: int, *, cancel: CancelToken | None = None
    ) -> DecodedFrame:
        """取解码帧（按需解码 + 缓存，章程 VI.2）。"""
        cached = self._frame_cache.get(decode_order)
        if cached is not None:
            return cached

        idx = self.require_index()
        entry = idx.entry(decode_order)
        if entry is None:
            return DecodedFrame.failed(
                decode_order,
                f"帧号超出范围（0–{idx.frame_count - 1}）",
                state=AvailabilityState.UNAVAILABLE_UNSUPPORTED,
            )

        width, height = self._dimensions(entry)
        if width is None or height is None:
            return DecodedFrame.failed(
                decode_order, "无法确定图像尺寸（参数集缺失）"
            )

        plan = plan_decode(
            idx,
            decode_order,
            cached_frames=set(self._frame_cache.keys()),
            batch=self.config.decode.batch_frames,
            frame_bytes=width * height * 3 // 2,
        )
        if plan is None:
            cached = self._frame_cache.get(decode_order)
            if cached is not None:
                return cached
            return DecodedFrame.failed(decode_order, "无法制定解码计划")

        from video_analyzer.adapters.backend import decode_range

        frames = decode_range(
            self.es.data_path,
            start_frame=plan.start_frame,
            count=plan.count,
            width=width,
            height=height,
            pix_fmt=self._pix_fmt(entry),
            cancel=cancel,
        )
        for f in frames:
            self._frame_cache.put(f.decode_order, f)

        result = self._frame_cache.get(decode_order)
        return result or DecodedFrame.failed(decode_order, "解码未产出该帧")

    def _dimensions(self, entry: FrameIndexEntry) -> tuple[int | None, int | None]:
        """从该帧引用的 SPS 版本取尺寸 —— 不是用轨道信息。

        分辨率中途变化的流里，轨道信息只反映首个 SPS。
        """
        idx = self.require_index()
        if idx.parse_result and entry.sps_ref:
            sps = idx.parse_result.store.sps_versions.get(entry.sps_ref)
            if sps is not None:
                return sps.width, sps.height
        return self.track.width, self.track.height

    def _pix_fmt(self, entry: FrameIndexEntry) -> str:
        idx = self.require_index()
        if idx.parse_result and entry.sps_ref:
            sps = idx.parse_result.store.sps_versions.get(entry.sps_ref)
            if sps is not None:
                base = {0: "gray", 1: "yuv420p", 2: "yuv422p", 3: "yuv444p"}.get(
                    sps.chroma_format_idc, "yuv420p"
                )
                if sps.bit_depth_luma > 8:
                    return f"{base}10le"
                return base
        return self.track.pixel_format or "yuv420p"

    def gop_range(self, decode_order: int) -> tuple[int, int]:
        return gop_of(self.require_index(), decode_order)

    # ------------------------------------------------------------ 逐块

    def blocks(
        self, decode_order: int, *, cancel: CancelToken | None = None
    ) -> BlockInfoSet:
        """取逐块数据（按需 + 缓存）。

        不可用时返回 unavailable 的 BlockInfoSet 而非抛异常 ——
        「这一帧拿不到逐块数据」是正常状态（FR-031、章程 I.1）。
        """
        cached = self._block_cache.get(decode_order)
        if cached is not None:
            return cached

        provider = self._block_provider()
        if provider is None:
            result = BlockInfoSet.unavailable(
                decode_order,
                AvailabilityState.UNAVAILABLE_TOOL_MISSING,
                "逐块分析不可用（缺少 PyAV 或 FFmpeg）",
            )
        else:
            result = provider.get_blocks(self.es, decode_order)
            result = self._enrich_blocks(result, decode_order)

        self._block_cache.put(decode_order, result)
        return result

    def blocks_for_overlay(
        self, decode_order: int, kind: OverlayKind
    ) -> BlockInfoSet:
        """取适合该叠加层的逐块数据。

        多数叠加层用 `blocks()` 即可。两个 VVC 特有的叠加层不同：

        * **GPM / 仿射** —— 数据只在 VTM 的 `_ALL` 通道输出，
          需 provider 的 `get_geometry`（会触发一次额外解码）
        * **色度树** —— 由 `chroma_blocks()` 单独取

        **按能力而非按 codec 判断**（用 `hasattr`）——
        `core/` 不该写 `if codec == "vvc"`，那会让每加一个标准
        就改一次 core（SC-204/206 度量的正是这一点）。
        """
        if kind in (OverlayKind.GEO_PARTITION, OverlayKind.AFFINE_CONTROL):
            provider = self._block_provider()
            getter = getattr(provider, "get_geometry", None)
            if getter is None:
                return BlockInfoSet.unavailable(
                    decode_order,
                    AvailabilityState.UNAVAILABLE_TOOL_MISSING,
                    "该编码标准无几何划分/仿射数据",
                )
            return getter(self.es, decode_order)
        return self.blocks(decode_order)

    def chroma_blocks(self, decode_order: int) -> BlockInfoSet:
        """取色度树的逐块数据（VVC 双树特有，P7 的分量切换用）。

        与 `blocks()` 并列而非加参数：其余三个标准没有独立的色度树，
        给 `blocks()` 加一个恒为 None 的分量参数会污染通用接口。
        provider 不支持时如实返回 unavailable。
        """
        provider = self._block_provider()
        getter = getattr(provider, "get_chroma_blocks", None)
        if getter is None:
            return BlockInfoSet.unavailable(
                decode_order,
                AvailabilityState.UNAVAILABLE_TOOL_MISSING,
                "该编码标准无独立的色度划分树",
            )
        return getter(self.es, decode_order)

    def _block_provider(self):
        """按 codec 选逐块数据来源。

        H.264 走 FFmpeg side data（子进程 + PyAV），
        HEVC 走 libde265（进程内 C API），AV1 走 libaom inspect（子进程 JSON），
        VVC 走 VTM 的 VTMBMS trace（子进程文本）—— 四种形态完全不同
        但满足同一协议（v0.2 SC-206 的检验点，v0.4 第三次检验）。
        """
        if self._blocks_provider is not None:
            return self._blocks_provider

        codec = self.track.codec
        if codec == "hevc":
            from video_analyzer.adapters.libde265 import bindings
            from video_analyzer.adapters.libde265.blockdata import (
                Libde265BlockDataProvider,
            )

            if not bindings.available():
                return None
            self._blocks_provider = Libde265BlockDataProvider(self.es.data_path)
            return self._blocks_provider

        if codec == "av1":
            from video_analyzer.adapters.libaom.blockdata import (
                LibaomBlockDataProvider,
                available as libaom_available,
            )

            if not libaom_available():
                return None
            # OBU→IVF 封装需要尺寸 —— 从序列头取（章程 I.1：不猜）
            width = height = None
            if self.index and self.index.parse_result:
                headers = getattr(
                    self.index.parse_result, "sequence_headers", None
                )
                if headers:
                    width, height = headers[0].width, headers[0].height
            self._blocks_provider = LibaomBlockDataProvider(
                self.es.data_path, width=width, height=height
            )
            return self._blocks_provider

        if codec == "vvc":
            from video_analyzer.adapters.vtm.blockdata import (
                VtmBlockDataProvider,
                available as vtm_available,
            )

            if not vtm_available():
                return None
            self._blocks_provider = VtmBlockDataProvider(self.es.data_path)
            return self._blocks_provider

        from video_analyzer.adapters.ffmpeg.blockdata import (
            FfmpegBlockDataProvider,
            pyav_available,
        )

        if not pyav_available():
            return None
        self._blocks_provider = FfmpegBlockDataProvider(self.es.data_path)
        return self._blocks_provider

    def _enrich_blocks(self, blocks: BlockInfoSet, decode_order: int) -> BlockInfoSet:
        """补充逐块来源拿不到但语法层已知的信息。

        目前只有 slice_index，且**只有 H.264 需要**：
        FFmpeg side data 不含切片归属，须从 slice header 的
        first_mb_in_slice 推导。

        HEVC 不走这条路 —— libde265 的 ctb_slice_index 直接给出切片归属，
        比从语法层推导更可靠（它是解码器的内部状态）。
        """
        if not blocks.ok or self.index is None:
            return blocks
        if self.track.codec != "h264":
            return blocks
        entry = self.index.entry(decode_order)
        if entry is None or entry.slice_count <= 1:
            return blocks

        idx = self.require_index()
        if idx.parse_result is None:
            return blocks
        starts = sorted(
            s.header.first_mb_in_slice
            for s in idx.parse_result.slices
            if s.nal_index in entry.nal_indices
        )
        if len(starts) <= 1:
            return blocks

        mb_w = blocks.mb_width or 0
        if not mb_w:
            return blocks

        import bisect

        enriched = tuple(
            b.model_copy(
                update={
                    "slice_index": bisect.bisect_right(
                        starts, (b.y // 16) * mb_w + (b.x // 16)
                    )
                    - 1
                }
            )
            for b in blocks.blocks
        )
        return blocks.model_copy(update={"blocks": enriched})

    def overlay(
        self, decode_order: int, kind, *, opacity: float = 0.6
    ):
        """构造指定叠加层（FR-027）。"""
        from video_analyzer.core.overlay_builder import build_overlay

        return build_overlay(kind, self.blocks(decode_order), opacity=opacity)

    # ------------------------------------------------------------ 诊断

    def cache_summary_zh(self) -> str:
        return (
            f"帧缓存 {len(self._frame_cache)} 项 / "
            f"{self._frame_cache.current_bytes / 1024 / 1024:.0f} MB，"
            f"{self._frame_cache.stats.summary_zh()}"
        )

    def clear_caches(self) -> None:
        self._frame_cache.clear()
        self._block_cache.clear()
        # provider 的二级缓存与常驻解码器也要放 —— 否则 session 清了
        # 缓存而 provider 仍握着文件句柄与解码器状态（v0.6）。
        # 按能力调用：只有需要常驻解码器的 provider 才有 close()。
        provider = self._blocks_provider
        for name in ("clear_caches", "close"):
            fn = getattr(provider, name, None)
            if fn is not None:
                fn()
