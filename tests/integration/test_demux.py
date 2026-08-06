"""容器解封装与 ES 抽取（T036/T038/T039、SC-001）。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from video_analyzer.demux.ffmpeg_demux import UnsupportedInput, extract_es, open_source
from video_analyzer.demux.probe import select_track
from video_analyzer.models.enums import AvailabilityState, ContainerKind
from video_analyzer.syntax.nal_scanner import scan

pytestmark = pytest.mark.needs_ffmpeg

CONTAINERS = ["basic.h264", "basic.mp4", "basic.ts", "basic.mkv"]
EXPECTED_FRAMES = 60


def _count_frames(path: Path) -> int:
    r = subprocess.run(
        [
            "ffprobe", "-v", "error", "-count_frames", "-select_streams", "v",
            "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    return int(r.stdout.strip().rstrip(","))


# ------------------------------------------------------------ SC-001

@pytest.mark.parametrize("name", CONTAINERS)
def test_extract_es_frame_count_matches(name, fixture_path, tmp_path):
    """SC-001：四种输入抽出的 ES 帧数须一致且可被 ffprobe 识别。"""
    src = open_source(fixture_path(name))
    track = select_track(src)
    out = tmp_path / f"{name}.es.h264"
    es = extract_es(src, track, out_path=out)

    assert es.data_path.exists()
    assert es.size_bytes > 0
    assert es.codec == "h264"
    assert es.format == "annexb"
    assert _count_frames(es.data_path) == EXPECTED_FRAMES


@pytest.mark.parametrize("name", CONTAINERS)
def test_extracted_es_starts_with_start_code(name, fixture_path, tmp_path):
    """导出的 ES 必须是 Annex-B（FR-003）。"""
    src = open_source(fixture_path(name))
    es = extract_es(src, select_track(src), out_path=tmp_path / "o.h264")
    head = es.read_bytes()[:8]
    assert head.startswith(b"\x00\x00\x01") or head.startswith(b"\x00\x00\x00\x01")


@pytest.mark.parametrize("name", CONTAINERS)
def test_extracted_es_has_parameter_sets_before_first_slice(name, fixture_path, tmp_path):
    """SPS/PPS 必须在首个切片之前（FR-003：extradata 前置）。"""
    src = open_source(fixture_path(name))
    es = extract_es(src, select_track(src), out_path=tmp_path / "o.h264")
    nals = scan(es.read_bytes())
    first_slice = next(i for i, n in enumerate(nals) if n.is_vcl)
    types_before = {n.nal_type for n in nals[:first_slice]}
    assert 7 in types_before, "首个切片前无 SPS"
    assert 8 in types_before, "首个切片前无 PPS"


# ------------------------------------------------------- 容器识别

def test_container_kinds_detected(fixture_path):
    expected = {
        "basic.h264": ContainerKind.RAW_ANNEXB,
        "basic.mp4": ContainerKind.MP4,
        "basic.ts": ContainerKind.MPEGTS,
        "basic.mkv": ContainerKind.MATROSKA,
    }
    for name, kind in expected.items():
        assert open_source(fixture_path(name)).container is kind


def test_track_metadata_populated(fixture_path):
    src = open_source(fixture_path("basic.mp4"))
    t = select_track(src)
    assert (t.width, t.height) == (640, 480)
    assert t.profile == "High"
    assert t.frame_rate is not None and float(t.frame_rate) == 25.0
    assert t.bit_depth == 8
    assert t.is_supported


# -------------------------------------------- 时间戳（章程 I.1、FR-005）

def test_bare_stream_timestamps_unavailable_not_zero(fixture_path, tmp_path):
    """裸流：时间戳标记为不可用，**不能填 0** 冒充从零开始。"""
    src = open_source(fixture_path("basic.h264"))
    es = extract_es(src, select_track(src), out_path=tmp_path / "o.h264")
    ts = es.timestamps
    assert ts.availability is AvailabilityState.UNAVAILABLE_UNSUPPORTED
    assert ts.pts_list is None
    assert ts.dts_list is None
    assert ts.pts_at(0) is None
    assert ts.reason_zh


@pytest.mark.parametrize("name", ["basic.mp4", "basic.ts", "basic.mkv"])
def test_container_timestamps_available(name, fixture_path, tmp_path):
    src = open_source(fixture_path(name))
    es = extract_es(src, select_track(src), out_path=tmp_path / "o.h264")
    assert es.timestamps.availability is AvailabilityState.AVAILABLE
    assert es.timestamps.pts_list
    assert es.timestamps.pts_at(0) is not None


def test_bare_stream_duration_is_none(fixture_path):
    """裸流无时长信息 —— None 而非 0。"""
    assert open_source(fixture_path("basic.h264")).duration_sec is None


# ------------------------------------------------ 多轨（T038、FR-002）

def test_multi_track_enumeration(fixture_path):
    src = open_source(fixture_path("multi_stream.ts"))
    assert len(src.tracks) == 3
    assert len(src.video_tracks) == 2
    assert {t.codec_type for t in src.tracks} == {"video", "audio"}


def test_multi_track_selection_by_index(fixture_path, tmp_path):
    src = open_source(fixture_path("multi_stream.ts"))
    vids = src.video_tracks
    # 两路视频分辨率不同，据此确认选中的是哪一路
    t0 = select_track(src, vids[0].index)
    t1 = select_track(src, vids[1].index)
    assert (t0.width, t0.height) == (640, 480)
    assert (t1.width, t1.height) == (320, 240)

    es = extract_es(src, t1, out_path=tmp_path / "second.h264")
    assert _count_frames(es.data_path) == EXPECTED_FRAMES


def test_selecting_audio_track_rejected(fixture_path):
    src = open_source(fixture_path("multi_stream.ts"))
    audio = next(t for t in src.tracks if t.codec_type == "audio")
    with pytest.raises(UnsupportedInput) as ei:
        select_track(src, audio.index)
    assert "不是视频轨" in ei.value.message_zh


def test_selecting_nonexistent_track_rejected(fixture_path):
    src = open_source(fixture_path("multi_stream.ts"))
    with pytest.raises(UnsupportedInput):
        select_track(src, 99)


# ---------------------------------------------------- TS 连续性（FR-006）

def test_ts_continuity_check_runs(fixture_path, tmp_path):
    """正常 TS 不应报连续性问题。"""
    src = open_source(fixture_path("basic.ts"))
    es = extract_es(src, select_track(src), out_path=tmp_path / "o.h264")
    breaks = [i for i in es.container_issues if i.code == "TS_CONTINUITY_BREAK"]
    assert not breaks, f"正常 TS 误报连续性问题：{[i.message_zh for i in breaks[:3]]}"


def test_ts_continuity_detects_dropped_packets(fixture_path, tmp_path):
    """人为删掉若干 TS 包 —— 必须报出连续性中断。"""
    from video_analyzer.demux.ts_continuity import check_continuity

    data = fixture_path("basic.ts").read_bytes()
    # 删掉第 30–34 个包（跳过 PAT/PMT 区）
    damaged = data[: 188 * 30] + data[188 * 35 :]
    p = tmp_path / "damaged.ts"
    p.write_bytes(damaged)

    issues = check_continuity(p)
    assert any(i.code == "TS_CONTINUITY_BREAK" for i in issues), "未检出丢包"
    for i in issues:
        assert i.byte_offset is not None, "连续性问题必须带定位信息"


# --------------------------------------------------------- 错误处理

def test_non_video_input_raises_unsupported(tmp_path):
    p = tmp_path / "notvideo.txt"
    p.write_text("hello")
    with pytest.raises(UnsupportedInput):
        open_source(p)


def test_missing_file_raises_filenotfound(tmp_path):
    with pytest.raises(FileNotFoundError):
        open_source(tmp_path / "nope.mp4")
