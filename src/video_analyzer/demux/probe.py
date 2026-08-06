"""输入格式判定与轨道选择（T034）。"""

from __future__ import annotations

from pathlib import Path

from video_analyzer.adapters.ffmpeg.runner import CancelToken
from video_analyzer.demux.ffmpeg_demux import UnsupportedInput, open_source
from video_analyzer.models.stream import MediaSource, TrackInfo


def select_track(source: MediaSource, track_index: int | None = None) -> TrackInfo:
    """选择要分析的视频轨（FR-002）。

    :param track_index: None 表示自动选首个受支持的视频轨
    :raises UnsupportedInput: 指定的轨道不存在或不是受支持的视频轨
    """
    if track_index is None:
        track = source.default_video_track()
        if track is None:
            raise UnsupportedInput("输入不含视频轨道")
        if not track.is_supported:
            raise UnsupportedInput(
                f"视频轨编码 {track.codec} 暂不支持（v0.1 仅支持 H.264）"
            )
        return track

    for t in source.tracks:
        if t.index == track_index:
            if t.codec_type != "video":
                raise UnsupportedInput(f"轨道 {track_index} 不是视频轨（{t.codec_type}）")
            if not t.is_supported:
                raise UnsupportedInput(
                    f"轨道 {track_index} 的编码 {t.codec} 暂不支持"
                )
            return t
    raise UnsupportedInput(f"输入中不存在轨道 {track_index}")


def open_and_select(
    path: Path,
    track_index: int | None = None,
    *,
    cancel: CancelToken | None = None,
) -> tuple[MediaSource, TrackInfo]:
    """打开输入并选定轨道 —— CLI 与 GUI 的共用入口。"""
    source = open_source(path, cancel=cancel)
    return source, select_track(source, track_index)
