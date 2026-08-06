"""NAL 扫描：起始码变体、载荷内伪起始码、截断、AU 切分。"""

from __future__ import annotations

from video_analyzer.syntax.nal_scanner import (
    assign_access_units,
    scan,
    summarize,
)

SC3 = b"\x00\x00\x01"
SC4 = b"\x00\x00\x00\x01"


def _sps(payload: bytes = b"\xAA\xBB") -> bytes:
    return bytes([0x67]) + payload  # nal_ref_idc=3, type=7


def _pps(payload: bytes = b"\xCC") -> bytes:
    return bytes([0x68]) + payload  # type=8


def _idr(payload: bytes = b"\x88\x99") -> bytes:
    return bytes([0x65]) + payload  # nal_ref_idc=3, type=5


def _nonidr(payload: bytes = b"\x77") -> bytes:
    return bytes([0x41]) + payload  # nal_ref_idc=2, type=1


# ------------------------------------------------------------- 起始码识别


def test_three_byte_start_code():
    nals = scan(SC3 + _sps())
    assert len(nals) == 1
    n = nals[0]
    assert n.start_code_length == 3
    assert n.nal_type == 7
    assert n.nal_ref_idc == 3
    assert n.forbidden_zero_bit == 0


def test_four_byte_start_code():
    nals = scan(SC4 + _sps())
    assert nals[0].start_code_length == 4
    assert nals[0].payload_offset == 4


def test_mixed_start_code_lengths():
    data = SC4 + _sps() + SC3 + _pps() + SC4 + _idr()
    nals = scan(data)
    assert [n.start_code_length for n in nals] == [4, 3, 4]
    assert [n.nal_type for n in nals] == [7, 8, 5]


def test_leading_garbage_before_first_start_code():
    nals = scan(b"\xDE\xAD\xBE\xEF" + SC3 + _sps())
    assert len(nals) == 1
    assert nals[0].start_code_offset == 4


def test_no_start_code_returns_empty():
    assert scan(b"\xDE\xAD\xBE\xEF") == []


def test_empty_input_returns_empty():
    assert scan(b"") == []


# ------------------------------------------------- 载荷内不误判起始码

def test_epb_protected_payload_is_not_split():
    """载荷含 00 00 03 —— 这是 EPB，不是起始码，不能切开。"""
    payload = b"\x00\x00\x03\x01\x00\x00\x03\x02"
    nals = scan(SC4 + bytes([0x67]) + payload)
    assert len(nals) == 1, "EPB 被误判为起始码"
    assert nals[0].payload_length == 1 + len(payload)


def test_two_zeros_then_02_is_not_start_code():
    nals = scan(SC3 + bytes([0x67]) + b"\x00\x00\x02\xFF")
    assert len(nals) == 1


# --------------------------------------------------------- 长度与尾部零

def test_trailing_zeros_stripped_from_length():
    """NAL 末尾的对齐零不应算进 payload_length。"""
    data = SC3 + _sps(b"\xAA") + b"\x00\x00" + SC3 + _pps()
    nals = scan(data)
    # SPS 载荷是 0x67 0xAA，共 2 字节，尾部两个零字节被剔除
    assert nals[0].payload_length == 2


def test_total_length_includes_start_code():
    nals = scan(SC4 + _sps(b"\xAA"))
    assert nals[0].total_length == 4 + 2


def test_payload_bit_offset_is_absolute():
    nals = scan(b"\xFF" + SC4 + _sps())
    # 1 字节垃圾 + 4 字节起始码 → 载荷在字节 5，比特 40
    assert nals[0].payload_offset == 5
    assert nals[0].payload_bit_offset == 40


def test_payload_and_rbsp_body_extraction():
    data = SC3 + bytes([0x67]) + b"\x11\x22"
    nals = scan(data)
    assert nals[0].payload(data) == bytes([0x67, 0x11, 0x22])
    assert nals[0].rbsp_body(data) == b"\x11\x22"  # 跳过 NAL 头


# --------------------------------------------------------------- 截断

def test_start_code_at_eof_marks_truncated():
    nals = scan(SC3)
    assert len(nals) == 1
    assert nals[0].truncated


def test_last_nal_ending_in_zero_is_suspected_truncated():
    """合法 RBSP 尾部有 stop bit，末字节不会是 0x00。"""
    nals = scan(SC3 + bytes([0x65]) + b"\x11\x00")
    assert nals[-1].truncated


def test_complete_last_nal_not_marked_truncated():
    nals = scan(SC3 + bytes([0x65]) + b"\x11\x80")
    assert not nals[-1].truncated


def test_truncation_heuristic_has_known_blind_spot():
    """记录已知局限：末字节非 0x00 的截断在字节层面检测不到。

    真实的 corrupt_truncated.h264 就属于这种 —— 文件在切片中间被切断，
    但末字节恰好非零。字节层面无法判定切片是否完整，
    真正的检测靠 P4 的 slice header/data 解析上报 AnalysisIssue。

    此测试固化该行为，防止后人误以为 scan() 能捕获所有截断。
    """
    nals = scan(SC3 + bytes([0x65]) + b"\x11\xED")
    assert not nals[-1].truncated, "启发式不应误报"


def test_scan_does_not_raise_on_random_bytes():
    """坏流鲁棒性（章程 II.1）：任意字节都不能让扫描崩溃。"""
    import random

    rng = random.Random(1234)
    for _ in range(20):
        blob = bytes(rng.randrange(256) for _ in range(500))
        scan(blob)  # 不应抛异常


# ------------------------------------------------------------ AU 切分

def test_au_split_on_new_frame():
    data = SC4 + _sps() + SC3 + _pps() + SC3 + _idr() + SC3 + _nonidr()
    nals = scan(data)
    # 两个 VCL 各自 first_mb=0，即两帧
    out = assign_access_units(nals, {2: True, 3: True})
    assert [n.au_index for n in out] == [0, 0, 0, 1]


def test_multi_slice_frame_stays_one_au():
    """一帧多 slice：只有第一个 slice 的 first_mb_in_slice 为 0。"""
    data = SC3 + _idr() + SC3 + _idr() + SC3 + _idr()
    nals = scan(data)
    out = assign_access_units(nals, {0: True, 1: False, 2: False})
    assert [n.au_index for n in out] == [0, 0, 0]


def test_aud_starts_new_au():
    aud = bytes([0x09, 0x10])
    data = SC3 + _idr() + SC3 + aud + SC3 + _nonidr()
    nals = scan(data)
    out = assign_access_units(nals, {0: True, 2: True})
    assert out[0].au_index == 0
    assert out[1].au_index == 1
    assert out[2].au_index == 1


def test_parameter_set_after_vcl_starts_new_au():
    data = SC3 + _idr() + SC3 + _sps() + SC3 + _nonidr()
    nals = scan(data)
    out = assign_access_units(nals, {0: True, 2: True})
    assert out[0].au_index == 0
    assert out[1].au_index == 1  # SPS 是下一 AU 的前导


def test_missing_first_mb_info_defaults_to_new_frame():
    """信息缺失时保守处理：每个 VCL 各自成帧，不合并（避免帧数少算）。"""
    data = SC3 + _idr() + SC3 + _nonidr()
    nals = scan(data)
    out = assign_access_units(nals, {})
    assert [n.au_index for n in out] == [0, 1]


def test_summarize_counts_by_type():
    data = SC3 + _sps() + SC3 + _pps() + SC3 + _idr() + SC3 + _nonidr()
    counts = summarize(scan(data))
    assert counts["sps"] == 1
    assert counts["pps"] == 1
    assert counts["slice_idr"] == 1
    assert counts["slice_non_idr"] == 1
