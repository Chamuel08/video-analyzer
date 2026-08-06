"""AVCC ↔ Annex-B 转换（T037）。"""

from __future__ import annotations

import pytest

from video_analyzer.demux.annexb import (
    START_CODE,
    AvccError,
    avcc_sample_to_annexb,
    looks_like_annexb,
    parse_avcc,
)


def _make_avcc(sps: bytes, pps: bytes, nal_len_size: int = 4) -> bytes:
    out = bytearray()
    out.append(1)  # configurationVersion
    out.append(sps[1] if len(sps) > 1 else 100)  # profile
    out.append(0)
    out.append(30)  # level
    out.append(0xFC | (nal_len_size - 1))
    out.append(0xE0 | 1)  # 1 个 SPS
    out += len(sps).to_bytes(2, "big") + sps
    out.append(1)  # 1 个 PPS
    out += len(pps).to_bytes(2, "big") + pps
    return bytes(out)


def test_parse_avcc_basic():
    sps = bytes([0x67, 0x64, 0x00, 0x1E])
    pps = bytes([0x68, 0xCE, 0x3C, 0x80])
    cfg = parse_avcc(_make_avcc(sps, pps))
    assert cfg.configuration_version == 1
    assert cfg.nal_length_size == 4
    assert cfg.sps_list == (sps,)
    assert cfg.pps_list == (pps,)


def test_parse_avcc_nal_length_size_two():
    cfg = parse_avcc(_make_avcc(b"\x67\x42", b"\x68\xCE", nal_len_size=2))
    assert cfg.nal_length_size == 2


def test_parameter_sets_annexb_prefixes_start_codes():
    sps = bytes([0x67, 0x64])
    pps = bytes([0x68, 0xCE])
    cfg = parse_avcc(_make_avcc(sps, pps))
    assert cfg.parameter_sets_annexb == START_CODE + sps + START_CODE + pps


def test_parse_avcc_rejects_short_input():
    with pytest.raises(AvccError):
        parse_avcc(b"\x01\x64\x00")


def test_parse_avcc_rejects_wrong_version():
    data = bytearray(_make_avcc(b"\x67\x64", b"\x68\xCE"))
    data[0] = 2
    with pytest.raises(AvccError) as ei:
        parse_avcc(bytes(data))
    assert "configurationVersion" in str(ei.value)


def test_parse_avcc_detects_truncated_sps():
    """长度字段声明的比实际多 —— 必须报错而非静默截断。"""
    data = bytearray()
    data += bytes([1, 100, 0, 30, 0xFF, 0xE1])
    data += (100).to_bytes(2, "big") + b"\x67\x64"  # 声明 100 字节只给 2
    with pytest.raises(AvccError):
        parse_avcc(bytes(data))


# ------------------------------------------------------ 样本转换


def test_sample_conversion_single_nal():
    nal = bytes([0x65, 0x88, 0x99])
    sample = len(nal).to_bytes(4, "big") + nal
    assert avcc_sample_to_annexb(sample, 4) == START_CODE + nal


def test_sample_conversion_multiple_nals():
    a, b = bytes([0x65, 0x11]), bytes([0x41, 0x22, 0x33])
    sample = (
        len(a).to_bytes(4, "big") + a + len(b).to_bytes(4, "big") + b
    )
    assert avcc_sample_to_annexb(sample, 4) == START_CODE + a + START_CODE + b


def test_sample_conversion_two_byte_length():
    nal = bytes([0x65, 0xAA])
    sample = len(nal).to_bytes(2, "big") + nal
    assert avcc_sample_to_annexb(sample, 2) == START_CODE + nal


def test_sample_conversion_skips_zero_length():
    nal = bytes([0x65, 0xAA])
    sample = (0).to_bytes(4, "big") + len(nal).to_bytes(4, "big") + nal
    assert avcc_sample_to_annexb(sample, 4) == START_CODE + nal


def test_sample_conversion_tolerates_truncated_tail():
    """截断的样本不能崩 —— 已完整的 NAL 要保留（章程 II.1）。"""
    good = bytes([0x65, 0x11])
    sample = len(good).to_bytes(4, "big") + good + b"\x00\x00"
    out = avcc_sample_to_annexb(sample, 4)
    assert out == START_CODE + good


def test_sample_conversion_clamps_oversized_length():
    """声明长度超出实际数据 —— 取到末尾而非越界。"""
    sample = (999).to_bytes(4, "big") + bytes([0x65, 0x11])
    out = avcc_sample_to_annexb(sample, 4)
    assert out == START_CODE + bytes([0x65, 0x11])


def test_looks_like_annexb():
    assert looks_like_annexb(START_CODE + b"\x67\x64")
    assert looks_like_annexb(b"\x00\x00\x01\x67")
    assert not looks_like_annexb(b"\x00\x00\x00\x10ftypisom")
