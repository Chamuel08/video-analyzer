"""SC-004：与 ffmpeg trace_headers 逐元素零差异。

**这是 P4 最重要的测试**，也是自研解析器正确性的唯一客观保证（章程 I）。

比对三元组 (元素名, 值, 比特偏移)。任何差异都是缺陷 ——
不接受「已知差异」白名单。

trace_headers 输出格式（实测 ffmpeg 8.0.1）::

    [trace_headers @ 0x...] Sequence Parameter Set
    [trace_headers @ 0x...] 0           forbidden_zero_bit    0 = 0
    [trace_headers @ 0x...] 8           profile_idc    01100100 = 100

即 `<NAL 内比特偏移> <元素名> <比特串> = <值>`。
注意偏移是**该 NAL 内**从 forbidden_zero_bit 起算的，
而我们的 bit_offset 是 ES 绝对偏移，故需换算。
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from video_analyzer.syntax.h264.pps import parse_pps
from video_analyzer.syntax.h264.sps import parse_sps
from video_analyzer.syntax.nal_scanner import scan

pytestmark = pytest.mark.needs_ffmpeg

# 结构标题行（无 "=" 号）
_STRUCT_RE = re.compile(r"\[trace_headers[^\]]*\]\s+([A-Z][A-Za-z0-9 ()/-]+)$")
# 元素行：偏移 名称 比特串 = 值
_ELEM_RE = re.compile(
    r"\[trace_headers[^\]]*\]\s+(\d+)\s+(\S+)\s+([01]+)\s+=\s+(-?\d+)$"
)

STRUCT_TITLES = {
    "Sequence Parameter Set": 7,
    "Picture Parameter Set": 8,
    "Slice Header": 1,
    "Access Unit Delimiter": 9,
}


def _trace(path: Path) -> str:
    r = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "trace",
            "-i", str(path), "-c", "copy",
            "-bsf:v", "trace_headers", "-f", "null", "-",
        ],
        capture_output=True, text=True, check=False,
    )
    return r.stderr


def parse_trace(text: str) -> list[tuple[str, list[tuple[str, int, int]]]]:
    """解析 trace 输出为 [(结构名, [(元素名, 值, NAL内比特偏移)])]。"""
    out: list[tuple[str, list[tuple[str, int, int]]]] = []
    current: list[tuple[str, int, int]] | None = None
    for line in text.splitlines():
        line = line.rstrip()
        m = _ELEM_RE.match(line)
        if m and current is not None:
            offset, name, _bits, value = m.groups()
            current.append((name, int(value), int(offset)))
            continue
        m = _STRUCT_RE.match(line)
        if m:
            # **任何**标题行都要开新段落。若只在白名单标题上重置，
            # 未识别的结构（如 SEI）的元素会继续累积到上一个结构名下，
            # 导致 PPS 里出现 ff_byte 这类 SEI 元素。
            title = m.group(1).strip()
            current = []
            out.append((title, current))
    return [(t, e) for t, e in out if e]


def _our_sps_triples(path: Path) -> list[list[tuple[str, int, int]]]:
    """我们解析出的每个 SPS 的 (名称, 值, NAL 内比特偏移)。

    用 RBSP 坐标 + 8（NAL 头那一字节）—— trace_headers 报的也是
    RBSP 坐标系。若用 ES 绝对坐标，跨越 EPB 的字段会错位。
    """
    data = path.read_bytes()
    results = []
    for nal in scan(data):
        if nal.nal_type != 7:
            continue
        sps = parse_sps(nal.rbsp_body(data), (nal.payload_offset + 1) * 8)
        triples = [
            (name, value, rbsp_bit + 8)
            for name, value, rbsp_bit in sps.root.leaf_rbsp_triples()
        ]
        results.append(triples)
    return results


def _trace_sps_elements(text: str) -> list[list[tuple[str, int, int]]]:
    """trace 里每个 SPS 的元素，剔除 NAL 头的 4 个元素。"""
    header_names = {
        "forbidden_zero_bit",
        "nal_ref_idc",
        "nal_unit_type",
        "svc_extension_flag",
        "avc_3d_extension_flag",
        "nal_unit_header_svc_extension",
    }
    out = []
    for title, elems in parse_trace(text):
        if title != "Sequence Parameter Set":
            continue
        out.append([e for e in elems if e[0] not in header_names])
    return out


@pytest.mark.parametrize(
    "name",
    ["basic.h264", "tool_cabac.h264", "tool_cavlc.h264", "edge_10bit.h264", "edge_422.h264"],
)
def test_sps_elements_match_trace_headers(name, fixture_path):
    """SPS 全部语法元素的名称、值、比特偏移必须与 trace_headers 一致。"""
    path = fixture_path(name)
    trace_sps = _trace_sps_elements(_trace(path))
    ours = _our_sps_triples(path)

    assert trace_sps, "trace_headers 未输出任何 SPS"
    assert ours, "我们的解析器未产出任何 SPS"

    # 逐个 SPS 比对（同一流可能有多个）
    for idx, (theirs, mine) in enumerate(zip(trace_sps, ours)):
        their_map = {(n, o): v for n, v, o in theirs}
        my_map = {(n, o): v for n, v, o in mine}

        # 名称+偏移都对上的元素，值必须相同
        common = set(their_map) & set(my_map)
        value_diffs = [
            f"{n}@bit{o}: trace={their_map[(n, o)]} ours={my_map[(n, o)]}"
            for n, o in sorted(common)
            if their_map[(n, o)] != my_map[(n, o)]
        ]
        assert not value_diffs, f"SPS#{idx} 取值不一致：{value_diffs}"

        # trace 有而我们没有的元素 = 漏解析
        missing = sorted(set(their_map) - set(my_map))
        assert not missing, (
            f"SPS#{idx} 漏解析 {len(missing)} 个元素："
            f"{[f'{n}@bit{o}' for n, o in missing[:8]]}"
        )

        # 我们有而 trace 没有的 = 多读了（偏移错位的典型症状）
        extra = sorted(set(my_map) - set(their_map))
        assert not extra, (
            f"SPS#{idx} 多出 {len(extra)} 个元素（可能偏移错位）："
            f"{[f'{n}@bit{o}' for n, o in extra[:8]]}"
        )


def _our_pps_triples(path: Path) -> list[list[tuple[str, int, int]]]:
    data = path.read_bytes()
    results = []
    for nal in scan(data):
        if nal.nal_type != 8:
            continue
        pps = parse_pps(nal.rbsp_body(data), (nal.payload_offset + 1) * 8)
        results.append(
            [(n, v, b + 8) for n, v, b in pps.root.leaf_rbsp_triples()]
        )
    return results


def _trace_struct_elements(text: str, title_wanted: str) -> list[list[tuple[str, int, int]]]:
    header_names = {
        "forbidden_zero_bit",
        "nal_ref_idc",
        "nal_unit_type",
        "svc_extension_flag",
        "avc_3d_extension_flag",
    }
    return [
        [e for e in elems if e[0] not in header_names]
        for title, elems in parse_trace(text)
        if title == title_wanted
    ]


def _compare(theirs: list, mine: list, label: str) -> None:
    their_map = {(n, o): v for n, v, o in theirs}
    my_map = {(n, o): v for n, v, o in mine}

    common = set(their_map) & set(my_map)
    diffs = [
        f"{n}@bit{o}: trace={their_map[(n, o)]} ours={my_map[(n, o)]}"
        for n, o in sorted(common)
        if their_map[(n, o)] != my_map[(n, o)]
    ]
    assert not diffs, f"{label} 取值不一致：{diffs}"

    missing = sorted(set(their_map) - set(my_map))
    assert not missing, (
        f"{label} 漏解析 {len(missing)} 个："
        f"{[f'{n}@bit{o}' for n, o in missing[:8]]}"
    )
    extra = sorted(set(my_map) - set(their_map))
    assert not extra, (
        f"{label} 多出 {len(extra)} 个（可能偏移错位）："
        f"{[f'{n}@bit{o}' for n, o in extra[:8]]}"
    )


@pytest.mark.parametrize(
    "name",
    [
        "basic.h264",
        "tool_cabac.h264",
        "tool_cavlc.h264",
        "tool_8x8dct_on.h264",
        "tool_8x8dct_off.h264",
        "tool_deblock_off.h264",
        "edge_10bit.h264",
        "edge_multi_slice.h264",
    ],
)
def test_pps_elements_match_trace_headers(name, fixture_path):
    """PPS 全部语法元素与 trace_headers 一致。

    重点覆盖 8x8dct_off —— 该流的 PPS 无 High profile 扩展字段，
    验证 more_rbsp_data() 的判定正确。
    """
    path = fixture_path(name)
    theirs = _trace_struct_elements(_trace(path), "Picture Parameter Set")
    mine = _our_pps_triples(path)
    assert theirs and mine
    for idx, (t, m) in enumerate(zip(theirs, mine)):
        _compare(t, m, f"{name} PPS#{idx}")


def _our_slice_triples(path: Path) -> list[list[tuple[str, int, int]]]:
    from video_analyzer.syntax.h264.parser import parse_stream

    result = parse_stream(path.read_bytes())
    return [
        [(n, v, b + 8) for n, v, b in s.header.root.leaf_rbsp_triples()]
        for s in result.slices
    ]


@pytest.mark.parametrize(
    "name",
    [
        "basic.h264",
        "tool_cabac.h264",
        "tool_cavlc.h264",
        "tool_wpred_on.h264",
        "tool_deblock_off.h264",
        "tool_ref4.h264",
        "tool_direct_spatial.h264",
        "tool_direct_temporal.h264",
        "edge_multi_slice.h264",
    ],
)
def test_slice_header_elements_match_trace_headers(name, fixture_path):
    """slice header 全部语法元素与 trace_headers 一致。

    这是 P4 最难的部分：slice header 的解析依赖 SPS/PPS 上下文，
    且含参考列表重排、MMCO、加权预测表等条件分支。
    覆盖 direct_spatial/temporal 与 wpred 是为了走到那些分支。
    """
    path = fixture_path(name)
    theirs = _trace_struct_elements(_trace(path), "Slice Header")
    mine = _our_slice_triples(path)
    assert theirs, "trace_headers 未输出 Slice Header"
    assert mine, "我们未解析出任何 slice"
    # 只比对两者都有的部分（trace 可能因 -c copy 只处理部分 slice）
    for idx, (t, m) in enumerate(zip(theirs, mine)):
        _compare(t, m, f"{name} Slice#{idx}")


def test_slice_header_count_matches_trace(fixture_path):
    """slice 数量也要对得上 —— 漏解析 slice 不会被逐元素比对发现。"""
    path = fixture_path("edge_multi_slice.h264")
    theirs = _trace_struct_elements(_trace(path), "Slice Header")
    mine = _our_slice_triples(path)
    assert len(mine) == len(theirs), (
        f"slice 数不一致：trace={len(theirs)} ours={len(mine)}"
    )


def test_trace_parser_extracts_elements(fixture_path):
    """先确认 trace 解析器本身可用 —— 否则上面的测试会假通过。"""
    text = _trace(fixture_path("basic.h264"))
    parsed = parse_trace(text)
    assert parsed, "trace 输出解析失败"
    sps = [e for t, e in parsed if t == "Sequence Parameter Set"]
    assert sps and len(sps[0]) > 20, "SPS 元素数异常"
