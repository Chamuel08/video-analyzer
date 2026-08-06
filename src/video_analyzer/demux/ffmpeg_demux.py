"""容器 → ElementaryStream（T032、FR-001/003/004/005）。

产出物是**跨标准的统一契约**（章程 III）：后续标准只扩展 codec 取值，
`syntax/` 与 `adapters/` 的签名不变。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from video_analyzer.adapters.backend import (
    extract_annexb,
    probe_frame_timestamps,
    probe_media,
    supported_codecs,
)
from video_analyzer.adapters.ffmpeg.runner import CancelToken, ExternalToolError
from video_analyzer.models.enums import (
    AvailabilityState,
    ContainerKind,
    Severity,
)
from video_analyzer.models.issues import AnalysisIssue
from video_analyzer.models.stream import (
    ElementaryStream,
    MediaSource,
    StreamTimestamps,
    TrackInfo,
)

class UnsupportedInput(Exception):
    """输入不受支持（退出码 3 对应的情形）。"""

    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


def extract_es(
    source: MediaSource,
    track: TrackInfo,
    *,
    out_path: Path | None = None,
    cancel: CancelToken | None = None,
) -> ElementaryStream:
    """抽取指定轨道的 ES 为 Annex-B 文件。

    :param out_path: 不指定则写入临时目录（会话结束时清理）
    """
    if track.codec not in supported_codecs():
        raise UnsupportedInput(f"暂不支持的编码：{track.codec or '未知'}")

    if out_path is None:
        fd, name = tempfile.mkstemp(suffix=f".{track.codec}", prefix="va_es_")
        Path(name).unlink(missing_ok=True)
        out_path = Path(name)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    issues: list[AnalysisIssue] = []

    if source.container is ContainerKind.RAW_ANNEXB:
        # 裸流直接复制，不经 ffmpeg —— 保证字节完全一致，
        # 使所有偏移量与原文件对齐（章程 I.3）
        out_path.write_bytes(source.path.read_bytes())
        timestamps = StreamTimestamps.unavailable("裸流无容器时间戳")
    else:
        try:
            extract_annexb(
                source.path,
                track.index,
                track.codec,
                out_path,
                cancel=cancel,
            )
        except ExternalToolError as exc:
            raise UnsupportedInput(f"抽取 ES 失败：{exc.message_zh}") from exc
        timestamps = _collect_timestamps(source, track, cancel=cancel, issues=issues)

    if source.container is ContainerKind.MPEGTS:
        from video_analyzer.demux.ts_continuity import check_continuity

        issues.extend(check_continuity(source.path))

    return ElementaryStream(
        codec=track.codec,
        format="annexb",
        data_path=out_path,
        size_bytes=out_path.stat().st_size,
        timestamps=timestamps,
        origin_track=track.index,
        container_issues=tuple(issues),
    )


def _collect_timestamps(
    source: MediaSource,
    track: TrackInfo,
    *,
    cancel: CancelToken | None,
    issues: list[AnalysisIssue],
) -> StreamTimestamps:
    """取逐帧时间戳。缺失时如实标记，不填 0（FR-005、章程 I.1）。"""
    try:
        pts, dts = probe_frame_timestamps(source.path, cancel=cancel)
    except ExternalToolError as exc:
        issues.append(
            AnalysisIssue(
                severity=Severity.WARNING,
                code="INPUT_TIMESTAMP_PROBE_FAILED",
                message_zh=f"时间戳探测失败：{exc.message_zh}",
            )
        )
        return StreamTimestamps(
            availability=AvailabilityState.UNAVAILABLE_TOOL_MISSING,
            reason_zh="时间戳探测失败",
        )

    if not pts or all(p is None for p in pts):
        return StreamTimestamps.unavailable("容器未提供时间戳")

    return StreamTimestamps(
        availability=AvailabilityState.AVAILABLE,
        pts_list=tuple(p for p in pts if p is not None),
        dts_list=tuple(d for d in dts if d is not None),
        time_base=track.frame_rate and (1 / track.frame_rate) or None,
    )


def open_source(path: Path, *, cancel: CancelToken | None = None) -> MediaSource:
    """探测输入（FR-001/002）。

    :raises UnsupportedInput: 文件无视频轨或格式不支持
    """
    if not path.exists():
        raise FileNotFoundError(path)
    try:
        source = probe_media(path, cancel=cancel)
    except ExternalToolError as exc:
        # 区分「工具坏了」与「输入格式不认识」：ffprobe 能跑但报错 →
        # 是输入问题（退出码 3）；ffprobe 根本启动不了 → 工具问题（退出码 5）
        if "无法启动" in exc.message_zh:
            raise
        raise UnsupportedInput(f"无法识别输入格式：{exc.message_zh}") from exc

    if not source.video_tracks:
        raise UnsupportedInput("输入不含视频轨道")
    return source
