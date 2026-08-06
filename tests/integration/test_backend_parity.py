"""两套后端的等价性。

PyAV 与子进程实现必须产出**相同结果** —— 否则「按可用性自动选后端」
就变成了「结果取决于装了什么」，用户无法信任数据（章程 I）。

这些测试同时是打包可行性的保证：PyAV 路径能独立工作，
意味着打包后的 app 无需用户机器上有 ffmpeg。
"""

from __future__ import annotations

import numpy as np
import pytest

from video_analyzer.adapters.backend import Backend, select_backend

pytestmark = pytest.mark.needs_ffmpeg

CONTAINERS = ["basic.mp4", "basic.ts", "basic.mkv", "basic.h264"]


def _pyav_available() -> bool:
    try:
        import av  # noqa: F401
    except ImportError:
        return False
    return True


requires_pyav = pytest.mark.skipif(not _pyav_available(), reason="需要 PyAV")


# ------------------------------------------------------------ 后端选择


@requires_pyav
def test_pyav_preferred_when_available():
    """PyAV 可用时优先 —— 这是自包含分发的前提。"""
    assert select_backend() is Backend.PYAV


def test_explicit_backend_respected():
    assert select_backend(Backend.SUBPROCESS) is Backend.SUBPROCESS
    assert select_backend(Backend.PYAV) is Backend.PYAV


def test_falls_back_when_pyav_missing(monkeypatch):
    import sys
    from importlib.abc import MetaPathFinder

    class _Blocker(MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name == "av" or name.startswith("av."):
                raise ImportError("blocked")
            return None

    monkeypatch.setattr(sys, "meta_path", [_Blocker(), *sys.meta_path])
    monkeypatch.delitem(sys.modules, "av", raising=False)
    assert select_backend() is Backend.SUBPROCESS


# ------------------------------------------------------------ 探测等价


@requires_pyav
@pytest.mark.parametrize("name", CONTAINERS)
def test_probe_parity(name, fixture_path):
    """容器与视频轨字段必须一致。"""
    from video_analyzer.adapters.ffmpeg.probe import probe_media as cli
    from video_analyzer.adapters.pyav.probe import probe_media as pyav

    path = fixture_path(name)
    a, b = cli(path), pyav(path)

    assert a.container is b.container
    assert a.size_bytes == b.size_bytes
    assert len(a.tracks) == len(b.tracks)

    va = [t for t in a.tracks if t.codec_type == "video"]
    vb = [t for t in b.tracks if t.codec_type == "video"]
    for ta, tb in zip(va, vb):
        for field in (
            "codec", "codec_type", "width", "height", "profile", "level",
            "nb_frames", "bit_depth", "is_supported",
        ):
            assert getattr(ta, field) == getattr(tb, field), (
                f"{name} track{ta.index}.{field}: "
                f"cli={getattr(ta, field)!r} pyav={getattr(tb, field)!r}"
            )


@requires_pyav
@pytest.mark.parametrize("name", ["basic.mp4", "basic.ts", "basic.mkv"])
def test_timestamp_parity(name, fixture_path):
    from video_analyzer.adapters.ffmpeg.probe import probe_frame_timestamps as cli
    from video_analyzer.adapters.pyav.probe import probe_frame_timestamps as pyav

    path = fixture_path(name)
    pts_a, _ = cli(path)
    pts_b, _ = pyav(path)
    assert pts_a == pts_b


# ------------------------------------------------------------ 抽取等价


@requires_pyav
@pytest.mark.parametrize("name", ["basic.mp4", "basic.ts", "basic.mkv"])
def test_extract_produces_identical_bytes(name, fixture_path, tmp_path):
    """**ES 抽取必须字节完全一致** —— 所有比特偏移都以它为基准（章程 I.3）。

    若两个后端产出的 ES 不同，语法树的比特偏移就会因后端而异，
    用户拿着偏移去查原文件会对不上。
    """
    from video_analyzer.adapters.ffmpeg.extract import extract_annexb as cli
    from video_analyzer.adapters.pyav.extract import extract_annexb as pyav
    from video_analyzer.adapters.pyav.probe import probe_media

    path = fixture_path(name)
    track = next(
        t for t in probe_media(path).tracks if t.codec_type == "video"
    )

    a = tmp_path / "cli.h264"
    b = tmp_path / "pyav.h264"
    cli(path, track.index, track.codec, a)
    pyav(path, track.index, track.codec, b)

    assert a.read_bytes() == b.read_bytes(), (
        f"{name}: cli={a.stat().st_size} pyav={b.stat().st_size} 字节"
    )


# ------------------------------------------------------------ 解码等价


@requires_pyav
@pytest.mark.parametrize(
    "name,width,height,pix_fmt",
    [
        ("basic.h264", 640, 480, "yuv420p"),
        ("edge_10bit.h264", 320, 240, "yuv420p10le"),
        ("edge_422.h264", 320, 240, "yuv422p"),
    ],
)
def test_decode_pixel_identical(name, width, height, pix_fmt, fixture_path):
    """逐像素一致 —— 含 10-bit 与 4:2:2。"""
    from video_analyzer.adapters.ffmpeg.decode import decode_range as cli
    from video_analyzer.adapters.pyav.decode import decode_range as pyav

    path = fixture_path(name)
    kwargs = dict(start_frame=0, count=3, width=width, height=height, pix_fmt=pix_fmt)
    a = cli(path, **kwargs)
    b = pyav(path, **kwargs)

    assert len(a) == len(b) == 3
    for fa, fb in zip(a, b):
        assert fa.ok and fb.ok, f"{name}: cli={fa.error_zh} pyav={fb.error_zh}"
        assert fa.width == fb.width and fa.height == fb.height
        assert fa.bit_depth == fb.bit_depth
        assert len(fa.planes) == len(fb.planes)
        for i, (pa, pb) in enumerate(zip(fa.planes, fb.planes)):
            assert pa.shape == pb.shape, f"平面 {i} 形状不同"
            assert np.array_equal(pa, pb), f"{name} 帧 {fa.decode_order} 平面 {i} 像素不同"


@requires_pyav
def test_decode_mid_stream_parity(fixture_path):
    """中间帧（需前向解码）也要一致。"""
    from video_analyzer.adapters.ffmpeg.decode import decode_range as cli
    from video_analyzer.adapters.pyav.decode import decode_range as pyav

    path = fixture_path("basic.h264")
    kwargs = dict(start_frame=30, count=3, width=640, height=480)
    for fa, fb in zip(cli(path, **kwargs), pyav(path, **kwargs)):
        assert np.array_equal(fa.planes[0], fb.planes[0])


@requires_pyav
def test_unsupported_pix_fmt_degrades_in_both(fixture_path):
    from video_analyzer.adapters.ffmpeg.decode import decode_range as cli
    from video_analyzer.adapters.pyav.decode import decode_range as pyav

    path = fixture_path("basic.h264")
    kwargs = dict(start_frame=0, count=1, width=640, height=480, pix_fmt="rgb24")
    assert not cli(path, **kwargs)[0].ok
    assert not pyav(path, **kwargs)[0].ok


# ------------------------------------ 无 ffmpeg 时 PyAV 路径独立可用


@requires_pyav
def test_pyav_works_without_system_ffmpeg(fixture_path, tmp_path, monkeypatch):
    """**这是打包可行性的核心断言。**

    PyAV 自带 libav*（av/.dylibs/ 下 28 个 dylib，用 @loader_path 定位），
    故清空 PATH 后仍能完成探测、抽取、解码全流程。
    """
    monkeypatch.setenv("PATH", "")

    from video_analyzer.adapters.pyav.decode import decode_range
    from video_analyzer.adapters.pyav.extract import extract_annexb
    from video_analyzer.adapters.pyav.probe import probe_media

    path = fixture_path("basic.mp4")
    source = probe_media(path)
    track = next(t for t in source.tracks if t.codec_type == "video")
    assert track.width == 640

    es = tmp_path / "es.h264"
    extract_annexb(path, track.index, track.codec, es)
    assert es.stat().st_size > 0

    frames = decode_range(es, start_frame=0, count=2, width=640, height=480)
    assert all(f.ok for f in frames)


@requires_pyav
def test_full_session_without_system_ffmpeg(fixture_path, tmp_path, monkeypatch):
    """完整会话（索引 + 工具识别 + 解码 + 逐块）不依赖系统 ffmpeg。"""
    monkeypatch.setenv("PATH", "")

    from video_analyzer.core.session import AnalysisSession

    session = AnalysisSession.open(
        fixture_path("basic.mp4"), es_out=tmp_path / "es.h264"
    )
    session.build_index()

    assert session.frame_count == 60
    assert len(session.tools().tools) >= 20
    assert session.frame(3).ok
    blocks = session.blocks(3)
    assert blocks.ok and len(blocks.blocks) == 1200
