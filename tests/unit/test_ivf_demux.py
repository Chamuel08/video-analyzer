"""IVF 容器解封装（读方向，P1）。

`demux/ivf.py` 是读方向；`adapters/libaom/ivf.py` 是写方向
（OBU → IVF，供 inspect 消费）。两者互为逆操作，此处也验证往返一致。
"""

from __future__ import annotations

import struct

import pytest

from video_analyzer.demux.ivf import (
    IVF_FRAME_HEADER_SIZE,
    IVF_HEADER_SIZE,
    IvfError,
    extract_obu_stream,
    is_ivf,
    iter_frames,
    parse_header,
)


def _make_ivf(payloads: list[bytes], *, fourcc: bytes = b"AV01",
              width: int = 320, height: int = 240,
              frame_count: int | None = None) -> bytes:
    """造一个最小 IVF 文件。"""
    out = bytearray(b"DKIF")
    out += struct.pack("<H", 0)
    out += struct.pack("<H", IVF_HEADER_SIZE)
    out += fourcc
    out += struct.pack("<H", width)
    out += struct.pack("<H", height)
    out += struct.pack("<I", 25)
    out += struct.pack("<I", 1)
    out += struct.pack("<I", len(payloads) if frame_count is None else frame_count)
    out += struct.pack("<I", 0)
    for i, p in enumerate(payloads):
        out += struct.pack("<I", len(p))
        out += struct.pack("<Q", i)
        out += p
    return bytes(out)


# ============================================ 文件头


def test_is_ivf_detects_signature():
    assert is_ivf(_make_ivf([b"\x00"]))
    assert not is_ivf(b"not an ivf file")
    assert not is_ivf(b"")


def test_parse_header_fields():
    data = _make_ivf([b"aa", b"bb"], width=1920, height=1080)
    h = parse_header(data)
    assert h.codec == "av1"
    assert (h.width, h.height) == (1920, 1080)
    assert (h.frame_rate_num, h.frame_rate_den) == (25, 1)
    assert h.frame_count == 2
    assert h.header_size == IVF_HEADER_SIZE


def test_parse_header_rejects_non_ivf():
    with pytest.raises(IvfError, match="不是 IVF"):
        parse_header(b"X" * 64)


def test_parse_header_rejects_short_input():
    with pytest.raises(IvfError, match="不完整"):
        parse_header(b"DKIF" + b"\x00" * 8)


def test_unknown_fourcc_is_reported_not_fatal():
    """未知 fourcc 须告警而非抛异常 —— 仍按 AV1 尝试。"""
    data = _make_ivf([b"payload"], fourcc=b"XXXX")
    obu, issues = extract_obu_stream(data)
    assert obu == b"payload"
    assert any("fourcc" in m for m in issues)


def test_non_av1_codec_is_reported():
    data = _make_ivf([b"payload"], fourcc=b"VP90")
    _obu, issues = extract_obu_stream(data)
    assert any("vp9" in m for m in issues)


# ============================================ 逐帧


def test_iter_frames_yields_payloads_in_order():
    payloads = [b"first", b"second", b"third"]
    got = list(iter_frames(_make_ivf(payloads)))
    assert [p for _pts, p in got] == payloads
    assert [pts for pts, _p in got] == [0, 1, 2]


def test_iter_frames_on_empty_stream():
    assert list(iter_frames(_make_ivf([]))) == []


def test_extract_concatenates_payloads():
    """IVF 每帧载荷本身就是 OBU 序列，拼接即得裸 OBU 流。"""
    obu, issues = extract_obu_stream(_make_ivf([b"aa", b"bb", b"cc"]))
    assert obu == b"aabbcc"
    assert not issues


# ============================================ 坏流（章程 I.2）


def test_truncated_payload_keeps_earlier_frames():
    """载荷截断：已完整的帧仍须取出，并报告尾部异常。"""
    data = _make_ivf([b"good", b"alsogood"])
    truncated = data[:-3]  # 削掉最后一帧的尾部

    obu, issues = extract_obu_stream(truncated)
    assert obu == b"good", "第一帧应完好保留"
    assert issues, "截断须报告"
    assert any("截断" in m or "声明" in m for m in issues)


def test_truncated_frame_header_stops_cleanly():
    """帧头本身截断 —— 不得越界读。"""
    data = _make_ivf([b"good"])
    partial = data + b"\x01\x02\x03"  # 不足 12 字节的帧头
    obu, issues = extract_obu_stream(partial)
    assert obu == b"good"
    assert any("截断" in m for m in issues)


def test_frame_count_mismatch_is_reported():
    """文件头声明的帧数与实际不符须告警（边写边封的工具常留错值）。"""
    data = _make_ivf([b"a", b"b"], frame_count=99)
    _obu, issues = extract_obu_stream(data)
    assert any("99" in m for m in issues)


def test_header_only_file_yields_empty_stream():
    obu, _issues = extract_obu_stream(_make_ivf([]))
    assert obu == b""


# ============================================ 与写方向的往返


def test_roundtrip_with_libaom_writer(tmp_path):
    """`adapters/libaom/ivf.obu_stream_to_ivf` 的输出须能被本模块读回。

    两个方向由不同模块实现（写在 adapters，读在 demux），
    往返一致性防止两边对格式的理解产生分歧。
    """
    from video_analyzer.adapters.libaom.ivf import obu_stream_to_ivf

    # 造一条含两个时间单元的 OBU 流：TD + 载荷，重复两次
    td = b"\x12\x00"                      # temporal delimiter, size 0
    frame = b"\x32\x03abc"                # OBU_FRAME(6), has_size, size 3
    obu_stream = td + frame + td + frame

    ivf_path = tmp_path / "rt.ivf"
    written = obu_stream_to_ivf(obu_stream, ivf_path, width=320, height=240)
    assert written == 2, f"应封出 2 个时间单元，实为 {written}"

    data = ivf_path.read_bytes()
    assert is_ivf(data)
    recovered, issues = extract_obu_stream(data)
    assert recovered == obu_stream, "往返后字节应完全一致"
    assert not issues, f"往返不应产生告警：{issues}"


def test_roundtrip_preserves_real_fixture(fixture_path, tmp_path):
    """真实码流的往返：OBU → IVF → OBU 须字节一致。"""
    from video_analyzer.adapters.libaom.ivf import obu_stream_to_ivf

    original = fixture_path("av1_basic.obu").read_bytes()
    ivf_path = tmp_path / "real.ivf"
    obu_stream_to_ivf(original, ivf_path, width=320, height=240)

    recovered, _issues = extract_obu_stream(ivf_path.read_bytes())
    assert recovered == original, "真实码流往返后字节不一致"


def test_frame_header_size_field_is_honoured():
    """文件头声明的 header_size 若大于 32，须按声明跳过。"""
    payload = b"data"
    data = bytearray(_make_ivf([payload]))
    extra = 8
    struct.pack_into("<H", data, 6, IVF_HEADER_SIZE + extra)
    # 在文件头与首帧之间插入 extra 字节
    padded = bytes(data[:IVF_HEADER_SIZE]) + b"\x00" * extra + bytes(
        data[IVF_HEADER_SIZE:]
    )
    got = list(iter_frames(padded))
    assert [p for _pts, p in got] == [payload]
