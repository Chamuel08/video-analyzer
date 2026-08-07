"""ES 抽取（PyAV 实现）。

替代 ``ffmpeg -c copy -bsf h264_mp4toannexb`` 子进程。
实测三种容器（MP4/TS/MKV）产出的字节与子进程实现**完全一致**。
"""

from __future__ import annotations

from pathlib import Path

_BSF_BY_CODEC = {
    "h264": "h264_mp4toannexb",
    "hevc": "hevc_mp4toannexb",
    # AV1 的 OBU 在容器里已是标准形式，无需 bsf 转换 ——
    # 但需要一个占位以通过 supported_codecs 检查
    "av1": None,
    "vvc": "vvc_mp4toannexb",
}


class ExtractError(Exception):
    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


def supported_codecs() -> frozenset[str]:
    return frozenset(_BSF_BY_CODEC)


def extract_annexb(
    source_path: Path,
    track_index: int,
    codec: str,
    out_path: Path,
    *,
    cancel=None,
) -> None:
    """把指定轨道转封装为 Annex-B ES 文件。

    :raises KeyError: codec 无对应 bsf
    :raises ExtractError: 抽取失败
    """
    import av
    from av.bitstream import BitStreamFilterContext

    bsf_name = _BSF_BY_CODEC[codec]

    try:
        container = av.open(str(source_path))
    except Exception as exc:  # noqa: BLE001
        raise ExtractError(f"无法打开输入：{exc}") from exc

    try:
        stream = next(
            (s for s in container.streams if s.index == track_index), None
        )
        if stream is None:
            raise ExtractError(f"输入中不存在轨道 {track_index}")

        # AV1 的 OBU 在容器里已是标准形式 —— 直接写包，无需 bsf
        bsf = (
            BitStreamFilterContext(bsf_name, in_stream=stream)
            if bsf_name
            else None
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)

        with out_path.open("wb") as f:
            for i, packet in enumerate(container.demux(stream)):
                if cancel is not None and i % 64 == 0:
                    cancel.raise_if_cancelled()
                # demux 末尾会产出无时间戳的 flush 包
                if packet.pts is None and packet.dts is None:
                    continue
                if bsf is None:
                    f.write(bytes(packet))
                else:
                    for filtered in bsf.filter(packet):
                        f.write(bytes(filtered))
    except ExtractError:
        raise
    except Exception as exc:  # noqa: BLE001
        from video_analyzer.adapters.ffmpeg.runner import Cancelled

        if isinstance(exc, Cancelled):
            raise
        raise ExtractError(f"抽取 ES 失败：{exc}") from exc
    finally:
        container.close()
