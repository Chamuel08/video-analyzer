"""VTM 逐块链路验证（v0.4 P6、SC-403）。

三件事：

1. 逐块数据与 VTM 原始 trace 一致（**直接调 DecoderApp 比对**，不自证）
2. QTMT 划分深度可取、BT/TT 可区分（SC-403）
3. VTM 缺失或码流含 IBC/Palette 时降级为 unavailable 而非崩溃
   （章程 IV.2 / I.1）

⚠️ 逐块 fixture 必须用 `vvc_ibc_off.266`：VTM 的统计设施遇到
IBC/Palette 会抛异常（research §8.1），而 vvenc 默认启用 IBC。
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from video_analyzer.adapters.vtm import blockdata as bd
from video_analyzer.adapters.vtm.vtmbms import group_by_block, parse_file
from video_analyzer.models.enums import AvailabilityState, SourceKind

requires_vtm = pytest.mark.skipif(
    not bd.available(), reason="vendor/vtm/DecoderApp 未构建（scripts/build_vtm.sh）"
)

CLEAN = "vvc_ibc_off.266"
"""能完整取数的双树 fixture（含双树帧，但划分是纯四叉树）。"""

QTMT = "vvc_qtmt.266"
"""带真实 BT/TT 划分的 fixture —— SC-403 用。

`faster` 预设实测产不出任何多类型树划分（vvc_ibc_off.266 全 10 帧
非方块数为 0），故 SC-403 需要专门用 medium 预设 + MaxMTTDepth=3
生成的流。见 scripts/gen_fixtures.py 的说明。
"""


@pytest.fixture(scope="module")
def raw_trace(tmp_path_factory):
    """直接调 DecoderApp 拿原始 trace，作为比对基准。"""
    if not bd.available():
        pytest.skip("VTM 未构建")
    src = Path(__file__).resolve().parents[1] / "fixtures" / CLEAN
    if not src.exists():
        pytest.skip(f"缺少测试码流 {CLEAN}")
    out = tmp_path_factory.mktemp("vtmraw") / "stats.txt"
    proc = subprocess.run(
        [
            str(bd.find_decoder()), "-b", str(src), "-o", "/dev/null",
            f"--TraceFile={out}", f"--TraceRule={bd.CHANNEL}:poc>=0",
        ],
        capture_output=True, text=True, timeout=300, check=False,
    )
    assert proc.returncode == 0, f"基准解码应当成功：{proc.stdout[-400:]}"
    return out


# ============================================ 与原始 trace 比对


@requires_vtm
def test_block_count_matches_raw_trace(fixture_path, raw_trace):
    """块数必须与原始 trace 的记录数一致（不多不少）。"""
    _header, by_poc = parse_file(raw_trace)
    pocs = list(by_poc)
    provider = bd.VtmBlockDataProvider(fixture_path(CLEAN))

    for idx, poc in enumerate(pocs):
        expected = group_by_block(by_poc[poc])
        luma = [r for r in expected if not r.is_chroma_tree]
        got = provider.get_blocks(None, idx)
        assert got.ok, f"帧 {idx} 应当可用：{got.unavailable_reason_zh}"
        assert len(got.blocks) == len(luma), f"帧 {idx} 亮度块数不符"
        assert got.poc == poc, "POC 出现顺序即解码顺序"


@requires_vtm
def test_qp_and_position_match_raw_trace(fixture_path, raw_trace):
    """逐块 QP 与位置逐项比对 —— 不是「看着像」。"""
    _header, by_poc = parse_file(raw_trace)
    poc = list(by_poc)[0]
    expected = {
        (r.x, r.y, r.width, r.height): r.values
        for r in group_by_block(by_poc[poc])
        if not r.is_chroma_tree
    }
    got = bd.VtmBlockDataProvider(fixture_path(CLEAN)).get_blocks(None, 0)

    for b in got.blocks:
        key = (b.x, b.y, b.width, b.height)
        assert key in expected, f"块 {key} 不在原始 trace 中"
        assert b.qp == expected[key].get("QP")
        assert b.mb_type_raw == expected[key].get("PredMode")


@requires_vtm
def test_source_is_vtm_trace(fixture_path):
    """来源标注不得含糊（章程 I.1）。"""
    got = bd.VtmBlockDataProvider(fixture_path(CLEAN)).get_blocks(None, 0)
    assert got.source is SourceKind.VTM_TRACE
    assert all(b.source is SourceKind.VTM_TRACE for b in got.blocks)


# ============================================ SC-403：QTMT 划分


@requires_vtm
def test_qtmt_depths_present(fixture_path):
    """QT/BT/MT 深度必须都在 extra 里 —— SC-403 的数据基础。"""
    got = bd.VtmBlockDataProvider(fixture_path(CLEAN)).get_blocks(None, 0)
    assert got.ok
    for key in ("Depth", "QT_Depth", "BT_Depth", "MT_Depth"):
        assert any(key in b.extra for b in got.blocks), f"无 {key}"


@requires_vtm
def test_binary_and_ternary_splits_distinguishable(fixture_path):
    """BT 与 TT 必须能区分（SC-403）。

    两条独立证据：

    1. **几何** —— QT 只产正方形，非方块的存在即 BT/TT 的直接证据
    2. **深度** —— `BT_Depth`/`MT_Depth` 大于 0 的块存在，
       且这两项与 `QT_Depth` 分开取（三项混为一谈就区分不了划分类型）
    """
    got = bd.VtmBlockDataProvider(fixture_path(QTMT)).get_blocks(None, 0)
    assert got.ok, got.unavailable_reason_zh

    nonsquare = [b for b in got.blocks if b.width != b.height]
    assert nonsquare, "该帧无非方块 CU —— BT/TT 未生效"

    def depths(key):
        return [
            b.extra[key].value for b in got.blocks
            if key in b.extra and b.extra[key].value is not None
        ]

    assert any(d > 0 for d in depths("BT_Depth")), "无 BT 划分"
    assert any(d > 0 for d in depths("MT_Depth")), "无 MT 划分"
    assert any(d > 0 for d in depths("QT_Depth")), "无 QT 划分"


@requires_vtm
def test_mt_depth_matches_raw_trace_per_block(fixture_path, tmp_path):
    """MT_Depth 逐块与原始 trace 比对 —— SC-403 不靠「有值」自证。"""
    src = fixture_path(QTMT)
    out = tmp_path / "qtmt.txt"
    proc = subprocess.run(
        [
            str(bd.find_decoder()), "-b", str(src), "-o", "/dev/null",
            f"--TraceFile={out}", f"--TraceRule={bd.CHANNEL}:poc>=0",
        ],
        capture_output=True, text=True, timeout=300, check=False,
    )
    assert proc.returncode == 0

    _header, by_poc = parse_file(out)
    poc = list(by_poc)[0]
    expected = {
        (r.x, r.y, r.width, r.height): r.values
        for r in group_by_block(by_poc[poc])
        if not r.is_chroma_tree
    }
    got = bd.VtmBlockDataProvider(src).get_blocks(None, 0)

    checked = 0
    for b in got.blocks:
        vals = expected[(b.x, b.y, b.width, b.height)]
        for key in ("QT_Depth", "BT_Depth", "MT_Depth"):
            if key in vals:
                assert b.extra[key].value == vals[key], f"{key} 于 ({b.x},{b.y})"
                checked += 1
    assert checked > 0


@requires_vtm
def test_extra_carries_declared_range_and_scale(fixture_path):
    """extra 的取值范围与 Scale 取自头部声明，不硬编码。"""
    got = bd.VtmBlockDataProvider(fixture_path(CLEAN)).get_blocks(None, 0)
    depth = next(b.extra["Depth"] for b in got.blocks if "Depth" in b.extra)
    assert depth.value_range == (0, 7)
    assert depth.kind == "range"


# ============================================ 双树（P7 的数据基础）


@requires_vtm
def test_dual_tree_chroma_blocks_separate_from_luma(fixture_path, raw_trace):
    """双树帧的色度树独立于亮度树，且几何可能与亮度全同。"""
    _header, by_poc = parse_file(raw_trace)
    provider = bd.VtmBlockDataProvider(fixture_path(CLEAN))

    found = False
    for idx, poc in enumerate(by_poc):
        recs = group_by_block(by_poc[poc])
        chroma = [r for r in recs if r.is_chroma_tree]
        got = provider.get_chroma_blocks(None, idx)
        if not chroma:
            assert not got.ok, "无色度记录时不得报 available"
            continue
        found = True
        assert len(got.blocks) == len(chroma)
        # 色度块不带 PredMode，但双树只用于帧内 —— 故标为帧内而非 unknown
        assert all(b.mb_type_raw is None for b in got.blocks)
    assert found, "没有任何帧启用双树，换 fixture"


@requires_vtm
def test_chroma_blocks_not_mixed_into_luma(fixture_path):
    """**回归**：色度项写的是亮度坐标，按坐标聚合会污染亮度记录。"""
    got = bd.VtmBlockDataProvider(fixture_path(CLEAN)).get_blocks(None, 0)
    for b in got.blocks:
        assert not any(k.endswith("_Chroma") for k in b.extra), (
            f"亮度块 ({b.x},{b.y}) 混进了色度项：{sorted(b.extra)}"
        )


# ============================================ 降级行为


@requires_vtm
def test_ibc_stream_reports_real_reason(fixture_path):
    """含 IBC 的流：错误信息要指向真正原因，不是笼统的「解码失败」。"""
    got = bd.VtmBlockDataProvider(fixture_path("vvc_ibc_on.266")).get_blocks(None, 0)
    assert not got.ok
    assert "IBC" in got.unavailable_reason_zh


@requires_vtm
def test_truncated_frame_not_served_as_complete(fixture_path):
    """**截断的帧不得当完整数据用**（章程 I.1）。

    VTM 在写出中途抛异常，最后一帧的统计是残缺的。
    早先的实现把它标成「本帧数据完整」——那是伪装数据完整性。
    """
    got = bd.VtmBlockDataProvider(fixture_path("vvc_geo_on.266")).get_blocks(None, 0)
    assert not got.ok
    assert got.blocks == ()


def test_missing_decoder_degrades_not_crashes(fixture_path, monkeypatch, tmp_path):
    """VTM 缺失时降级为 unavailable_tool_missing（章程 IV.2）。"""
    monkeypatch.setattr(bd, "candidate_paths", lambda: [tmp_path / "nope"])
    monkeypatch.delenv("VIDEO_ANALYZER_VTM_DECODER", raising=False)
    got = bd.VtmBlockDataProvider(fixture_path(CLEAN)).get_blocks(None, 0)
    assert got.availability is AvailabilityState.UNAVAILABLE_TOOL_MISSING
    assert "build_vtm" in got.unavailable_reason_zh


@requires_vtm
def test_frame_beyond_stream_length(fixture_path):
    got = bd.VtmBlockDataProvider(fixture_path(CLEAN)).get_blocks(None, 9999)
    assert got.availability is AvailabilityState.UNAVAILABLE_NOT_LOADED
    assert got.blocks == ()


@requires_vtm
def test_single_decode_serves_all_frames(fixture_path, monkeypatch):
    """一次解码填全部帧的缓存 —— 否则浏览 N 帧要跑 N 次 VTM。"""
    calls = []
    real = bd._run_decoder

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(bd, "_run_decoder", counting)
    provider = bd.VtmBlockDataProvider(fixture_path(CLEAN))
    for i in range(5):
        assert provider.get_blocks(None, i).ok
    assert len(calls) == 1, f"跑了 {len(calls)} 次解码"


@requires_vtm
def test_no_temp_files_left_behind(fixture_path):
    """单帧 UHD 约 25MB —— 临时目录必须清理。"""
    import tempfile

    before = set(Path(tempfile.gettempdir()).glob("va_vtm_*"))
    bd.VtmBlockDataProvider(fixture_path(CLEAN)).get_blocks(None, 0)
    after = set(Path(tempfile.gettempdir()).glob("va_vtm_*"))
    assert after == before


# ============================================ 协议一致性


@requires_vtm
def test_satisfies_block_data_provider_protocol(fixture_path):
    """第三种形态（子进程文本）仍满足同一协议（SC-206）。"""
    from video_analyzer.adapters.base import BlockDataProvider

    provider = bd.VtmBlockDataProvider(fixture_path(CLEAN))
    assert isinstance(provider, BlockDataProvider)
    assert provider.codec == "vvc"
