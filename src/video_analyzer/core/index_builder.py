"""帧索引构建（T059、FR-041、章程 VI.1）。

**只扫 NAL 边界 + 解析 slice header，不解码任何像素** ——
这是「打开 UHD 长流也能几秒内看到第一帧」的关键。

以生成器形式产出进度，支持取消（FR-042）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator

from video_analyzer.adapters.ffmpeg.runner import CancelToken, Cancelled
from video_analyzer.models.enums import FrameType
from video_analyzer.models.frame import FrameIndexEntry
from video_analyzer.models.issues import AnalysisIssue
from video_analyzer.models.stream import ElementaryStream
from video_analyzer.core.poc import assign_display_order
from video_analyzer.syntax import registry as syntax_registry

PROGRESS_STEP = 32
"""每处理多少个 AU 报一次进度。太密会拖慢，太疏则进度条不动。"""


@dataclass
class IndexProgress:
    """索引进度。"""

    done: int
    total: int
    stage_zh: str

    @property
    def fraction(self) -> float:
        return self.done / self.total if self.total else 0.0


@dataclass
class StreamIndex:
    """全流索引结果。索引完成后不可变（章程 VI 的数据流不变量 2）。"""

    entries: tuple[FrameIndexEntry, ...] = ()
    parse_result: Any | None = None
    """语法层解析结果 —— 类型随 codec 而异（h264/hevc 各有自己的 ParseResult）。"""
    issues: tuple[AnalysisIssue, ...] = ()
    is_light: bool = False
    """轻量索引：poc/slice_qp/参数集引用为 None，工具识别不可用。

    UI 与 CLI 须据此提示用户「完整信息需重新以完整模式索引」，
    不能把 None 当成真实的 0（章程 I.1）。
    """

    @property
    def frame_count(self) -> int:
        return len(self.entries)

    @property
    def idr_positions(self) -> tuple[int, ...]:
        """IDR 帧的解码序号 —— 随机访问的回溯目标（FR-019）。"""
        return tuple(e.decode_order for e in self.entries if e.is_idr)

    def entry(self, decode_order: int) -> FrameIndexEntry | None:
        if 0 <= decode_order < len(self.entries):
            return self.entries[decode_order]
        return None

    def by_display_order(self, display_order: int) -> FrameIndexEntry | None:
        for e in self.entries:
            if e.display_order == display_order:
                return e
        return None

    def nearest_idr_at_or_before(self, decode_order: int) -> int:
        """不晚于指定位置的最近 IDR。无 IDR 则返回 0。"""
        best = 0
        for pos in self.idr_positions:
            if pos <= decode_order:
                best = pos
            else:
                break
        return best

    def display_order_list(self) -> list[int | None]:
        return [e.display_order for e in self.entries]


LIGHT_MODE_FRAME_THRESHOLD = 600
"""超过此帧数自动启用轻量索引。

依据实测（章程 VI.1）：完整 slice header 解析在 UHD/3000 帧上耗时 21s，
而首帧可见根本不需要它。600 帧约合 24 秒素材，短流仍走完整模式
以便工具识别与 QP 立即可用。
"""


def build_index(
    es: ElementaryStream,
    *,
    cancel: CancelToken | None = None,
    light: bool | None = None,
) -> StreamIndex:
    """构建索引（阻塞式）。需要进度回报时用 build_index_iter。"""
    result = None
    for item in build_index_iter(es, cancel=cancel, light=light):
        if isinstance(item, StreamIndex):
            result = item
    assert result is not None
    return result


def build_index_iter(
    es: ElementaryStream,
    *,
    cancel: CancelToken | None = None,
    light: bool | None = None,
) -> Iterator[IndexProgress | StreamIndex]:
    """增量构建索引，yield 进度，最后 yield StreamIndex。

    :param light: 轻量模式（只预读 slice 前三个 ue(v)，不做完整 header 解析）。
        None 表示按帧数自动决定（见 LIGHT_MODE_FRAME_THRESHOLD）。
        轻量模式下 slice_qp 为 None、工具识别不可用 —— 章程 I.1：
        不可得就标 None，不猜。
    :raises Cancelled: cancel 被触发
    """
    data = es.read_bytes()

    yield IndexProgress(done=0, total=1, stage_zh="扫描 NAL 边界")
    if cancel:
        cancel.raise_if_cancelled()

    if light is None:
        # 先只扫 NAL 决定规模 —— 扫描本身很快（UHD/3000 帧仅 0.2s）
        from video_analyzer.syntax.nal_scanner import scan

        vcl_count = sum(1 for n in scan(data, codec=es.codec) if n.is_vcl)
        light = vcl_count > LIGHT_MODE_FRAME_THRESHOLD

    yield IndexProgress(
        done=0, total=1, stage_zh="轻量解析语法层" if light else "解析语法层"
    )
    if cancel:
        cancel.raise_if_cancelled()

    backend = syntax_registry.get(es.codec)
    parse_result = backend.parse_stream(data, slice_headers=not light)

    if light:
        yield from _build_light(es, parse_result, backend, cancel=cancel)
        return

    slices_by_au = parse_result.slices_by_au()
    au_indices = sorted(k for k in slices_by_au if k >= 0)
    total = len(au_indices)

    entries: list[FrameIndexEntry] = []
    issues: list[AnalysisIssue] = list(parse_result.issues)
    poc_state = backend.poc_state_factory()
    pocs: list[int | None] = []

    for i, au in enumerate(au_indices):
        if cancel and i % 8 == 0:
            cancel.raise_if_cancelled()

        au_slices = slices_by_au[au]
        first = au_slices[0]
        header = first.header
        sps = parse_result.store.sps_versions.get(first.sps_key)
        pps = parse_result.store.pps_versions.get(first.pps_key)

        # IRAP 判定走 registry —— 判定依据因标准而异（H.264 看 nal_type==5、
        # HEVC 看 16–23、AV1 看 frame_type），属语法层知识
        is_idr = backend.is_irap(nal_type=first.nal_type, header=header)
        if is_idr:
            # PocState 用 reset_at_idr，HevcPocState 用 reset
            reset = getattr(poc_state, "reset_at_idr", None) or poc_state.reset
            reset()

        poc: int | None = None
        if sps is not None:
            nal = next(
                (n for n in parse_result.nals if n.index == first.nal_index), None
            )
            nal_ref_idc = nal.nal_ref_idc if nal else 1
            try:
                poc = backend.compute_poc(
                    header=header,
                    sps=sps,
                    state=poc_state,
                    is_idr=is_idr,
                    nal_ref_idc=nal_ref_idc,
                    nal_type=first.nal_type,
                )
            except Exception:  # noqa: BLE001 — POC 算不出不该阻断索引
                poc = None
        pocs.append(poc)

        # 多 slice 时 QP 取均值；参数集缺失则为 None（不猜）
        qps = [
            s.header.slice_qp(pps) for s in au_slices
        ] if pps is not None else []
        slice_qp = sum(qps) / len(qps) if qps else None

        byte_offset = min(s.byte_offset for s in au_slices)
        size_bytes = _au_size(parse_result, au, len(data))

        entries.append(
            FrameIndexEntry(
                decode_order=i,
                poc=poc,
                frame_type=header.frame_type,
                is_idr=is_idr,
                is_reference=_is_reference(parse_result, first.nal_index),
                byte_offset=byte_offset,
                size_bytes=size_bytes,
                nal_indices=tuple(s.nal_index for s in au_slices),
                slice_count=len(au_slices),
                slice_qp=slice_qp,
                pts=es.timestamps.pts_at(i),
                dts=es.timestamps.dts_at(i),
                sps_ref=first.sps_key,
                pps_ref=first.pps_key,
            )
        )

        if i % PROGRESS_STEP == 0 or i == total - 1:
            yield IndexProgress(done=i + 1, total=total, stage_zh="建立帧索引")

    # 显示顺序需全流 POC 齐备后才能算，且须按 IDR 分段（POC 在 IDR 处重置）
    display = assign_display_order(pocs, [e.is_idr for e in entries])
    entries = [
        e.model_copy(update={"display_order": display[i]})
        for i, e in enumerate(entries)
    ]

    yield StreamIndex(
        entries=tuple(entries),
        parse_result=parse_result,
        issues=tuple(issues),
    )


def _build_light(
    es: ElementaryStream,
    parse_result: Any,
    backend: Any,
    *,
    cancel: CancelToken | None,
) -> Iterator[IndexProgress | StreamIndex]:
    """轻量索引：只用 slice 前三个 ue(v) 的信息建帧索引（章程 VI.1）。

    产出的 entry 中 ``poc`` / ``slice_qp`` 为 None —— 这两项需要完整
    slice header。章程 I.1：不可得标 None，不填 0。
    显示顺序退化为解码顺序（无 POC 无法重排）。
    """
    by_au = parse_result.light_slices_by_au()
    au_indices = sorted(k for k in by_au if k >= 0)
    total = len(au_indices)

    entries: list[FrameIndexEntry] = []
    for i, au in enumerate(au_indices):
        if cancel and i % 64 == 0:
            cancel.raise_if_cancelled()

        au_slices = by_au[au]
        first = au_slices[0]
        # IRAP 判定走 registry（同 _build_full）。
        # LightSlice 无 header 属性 —— 轻量模式本就拿不到帧类型，
        # 传 None 让各标准自行处理（H.264/HEVC 只看 nal_type，不用 header）
        is_idr = backend.is_irap(
            nal_type=first.nal_type, header=getattr(first, "header", None)
        )

        entries.append(
            FrameIndexEntry(
                decode_order=i,
                display_order=None,
                poc=None,
                frame_type=first.frame_type,
                is_idr=is_idr,
                is_reference=_is_reference(parse_result, first.nal_index),
                byte_offset=min(s.byte_offset for s in au_slices),
                size_bytes=_au_size(parse_result, au, 0),
                nal_indices=tuple(s.nal_index for s in au_slices),
                slice_count=len(au_slices),
                slice_qp=None,
                pts=es.timestamps.pts_at(i),
                dts=es.timestamps.dts_at(i),
                sps_ref=None,
                pps_ref=None,
            )
        )

        if i % PROGRESS_STEP == 0 or i == total - 1:
            yield IndexProgress(done=i + 1, total=total, stage_zh="建立帧索引（轻量）")

    yield StreamIndex(
        entries=tuple(entries),
        parse_result=parse_result,
        issues=tuple(parse_result.issues),
        is_light=True,
    )


def _au_size(result: Any, au_index: int, data_len: int) -> int:
    """AU 的字节大小 = 其全部 NAL 的 total_length 之和。"""
    return sum(
        n.total_length for n in result.raw_nals if n.au_index == au_index
    )


def _is_reference(result: Any, nal_index: int) -> bool | None:
    nal = next((n for n in result.nals if n.index == nal_index), None)
    return None if nal is None else nal.nal_ref_idc != 0
