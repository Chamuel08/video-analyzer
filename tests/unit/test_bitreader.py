"""bitreader：EPB 去除、ue/se 已知值、比特偏移、越界行为。

ue/se 的期望值取自 H.264 标准 §9.1 的码字表 —— 硬编码而非算出来，
这样实现错了测试才会失败（章程 VII.3）。
"""

from __future__ import annotations

import pytest

from video_analyzer.syntax.bitreader import (
    BitReader,
    BitstreamError,
    UnexpectedEnd,
    extract_rbsp,
)

# ---------------------------------------------------------------- EPB 去除


def test_epb_removed():
    assert extract_rbsp(bytes([0x00, 0x00, 0x03, 0x01])).data == bytes([0, 0, 1])


def test_epb_positions_recorded():
    r = extract_rbsp(bytes([0x00, 0x00, 0x03, 0x01]))
    assert r.epb_positions == (2,)


def test_two_consecutive_epb():
    """00 00 03 00 00 03 —— 两个 EPB 都要识别。

    这是最容易写错的情形：移除 EPB 后零计数必须归零，
    否则第二个 03 前的零字节数算错。
    """
    src = bytes([0x00, 0x00, 0x03, 0x00, 0x00, 0x03, 0x02])
    r = extract_rbsp(src)
    assert r.data == bytes([0x00, 0x00, 0x00, 0x00, 0x02])
    assert r.epb_positions == (2, 5)


def test_03_after_single_zero_is_not_epb():
    """只有一个前导零时 03 是普通数据，不能删。"""
    src = bytes([0x00, 0x03, 0x01])
    assert extract_rbsp(src).data == src


def test_03_not_after_zeros_is_kept():
    src = bytes([0xFF, 0x03, 0xFF])
    assert extract_rbsp(src).data == src


def test_no_epb_is_identity():
    src = bytes([0x67, 0x64, 0x00, 0x1E, 0xAC])
    r = extract_rbsp(src)
    assert r.data == src
    assert r.epb_positions == ()


def test_source_byte_mapping():
    r = extract_rbsp(bytes([0x00, 0x00, 0x03, 0xAA, 0xBB]))
    # RBSP = 00 00 AA BB；下标 2(AA) 在原始流中是下标 3
    assert r.to_source_byte(0) == 0
    assert r.to_source_byte(1) == 1
    assert r.to_source_byte(2) == 3
    assert r.to_source_byte(3) == 4


def test_source_bit_mapping_keeps_offset_within_byte():
    r = extract_rbsp(bytes([0x00, 0x00, 0x03, 0xAA]))
    assert r.to_source_bit(2 * 8 + 5) == 3 * 8 + 5


# ------------------------------------------------------------------- u(n)


def test_u_reads_msb_first():
    br = BitReader(bytes([0b10110010]))
    assert br.u(1) == 1
    assert br.u(2) == 0b01
    assert br.u(5) == 0b10010
    assert br.pos == 8


def test_u_spans_byte_boundary():
    br = BitReader(bytes([0xFF, 0x00]))
    assert br.u(12) == 0xFF0
    assert br.pos == 12


def test_u_zero_bits_returns_zero_without_advancing():
    br = BitReader(bytes([0xFF]))
    assert br.u(0) == 0
    assert br.pos == 0


def test_u_beyond_end_raises_with_offset():
    br = BitReader(bytes([0xFF]))
    br.u(4)
    with pytest.raises(UnexpectedEnd) as ei:
        br.u(8)
    assert ei.value.bit_offset == 4
    assert ei.value.code == "UNEXPECTED_END"


def test_peek_does_not_advance():
    br = BitReader(bytes([0xAB]))
    assert br.peek_bits(4) == 0xA
    assert br.pos == 0


# ------------------------------------------------------------------ ue(v)

# H.264 §9.1 表 9-1 的码字 → 值
UE_CASES = [
    ("1", 0),
    ("010", 1),
    ("011", 2),
    ("00100", 3),
    ("00101", 4),
    ("00110", 5),
    ("00111", 6),
    ("0001000", 7),
    ("0001111", 14),
    ("000010000", 15),
]


def _reader_from_bits(bits: str) -> BitReader:
    padded = bits + "1" + "0" * ((8 - (len(bits) + 1) % 8) % 8)
    data = bytes(int(padded[i : i + 8], 2) for i in range(0, len(padded), 8))
    return BitReader(data)


@pytest.mark.parametrize("bits,expected", UE_CASES)
def test_ue_known_values(bits: str, expected: int):
    br = _reader_from_bits(bits)
    assert br.ue() == expected
    assert br.pos == len(bits), "ue(v) 消费的比特数不对"


def test_ue_truncated_raises():
    br = BitReader(bytes([0x00]))  # 全零，永远等不到那个 1
    with pytest.raises(UnexpectedEnd):
        br.ue()


def test_ue_too_many_leading_zeros_raises():
    br = BitReader(bytes([0] * 8))
    with pytest.raises(BitstreamError) as ei:
        br.ue()
    assert ei.value.code in ("INVALID_UE", "UNEXPECTED_END")


# ------------------------------------------------------------------ se(v)

# §9.1.1 表 9-3：ue 值 k → se 值
SE_CASES = [
    ("1", 0),
    ("010", 1),
    ("011", -1),
    ("00100", 2),
    ("00101", -2),
    ("00110", 3),
    ("00111", -3),
    ("0001000", 4),
]


@pytest.mark.parametrize("bits,expected", SE_CASES)
def test_se_known_values(bits: str, expected: int):
    br = _reader_from_bits(bits)
    assert br.se() == expected


# --------------------------------------------------------- RBSP 尾部处理


def test_more_rbsp_data_false_at_stop_bit():
    # 数据 0b1010_1000：4 位负载 + stop bit + 3 个对齐零
    br = BitReader(bytes([0b10101000]))
    br.u(4)
    assert br.more_rbsp_data() is False


def test_more_rbsp_data_true_before_payload_end():
    br = BitReader(bytes([0b10101000]))
    br.u(2)
    assert br.more_rbsp_data() is True


def test_more_rbsp_data_false_on_all_zero():
    assert BitReader(bytes([0x00])).more_rbsp_data() is False


def test_rbsp_trailing_bits_consumes_alignment():
    br = BitReader(bytes([0b10101000]))
    br.u(4)
    br.rbsp_trailing_bits()
    assert br.is_byte_aligned()
    assert br.pos == 8


def test_rbsp_trailing_bits_rejects_zero_stop_bit():
    br = BitReader(bytes([0b10100000]))
    br.u(4)
    with pytest.raises(BitstreamError) as ei:
        br.rbsp_trailing_bits()
    assert ei.value.code == "BAD_TRAILING_BITS"


def test_byte_align_advances_to_boundary():
    br = BitReader(bytes([0xFF, 0xFF]))
    br.u(3)
    br.byte_align()
    assert br.pos == 8
