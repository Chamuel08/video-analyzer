"""HEVC 逐块提取（v0.2 P1）。

**两条最重要的测试**是位域语义的固化 —— research §7 列为"最容易被后人改错"：

1. `log2CbSize == 0` 表示块内单元而非尺寸 1 → 用面积覆盖率验证
2. QP 数组每单元都有效，不可套用 CB 起点过滤

第 1 条若写错，会产出「看似合理实则错误」的数据 —— 不崩溃、不报错，
只是宏块网格全乱。这正是 plan 标为最危险的失败模式。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from video_analyzer.adapters.libde265 import bindings
from video_analyzer.adapters.libde265.blockdata import (
    PRED_INTRA,
    PRED_SKIP,
    Libde265BlockDataProvider,
    _decode_cb_grid,
)
from video_analyzer.models.enums import (
    AvailabilityState,
    MbType,
    QpGranularity,
    SourceKind,
)

pytestmark = pytest.mark.skipif(
    not bindings.available(), reason="需要 libde265（scripts/build_libde265.sh）"
)

FRAME_AREA = 320 * 240


def _provider(fixture_path, name: str) -> Libde265BlockDataProvider:
    return Libde265BlockDataProvider(fixture_path(name))


# ============================================ 位域语义（最关键）


@pytest.mark.parametrize(
    "name", ["hevc_basic.h265", "hevc_ctu16.h265", "hevc_ctu32.h265"]
)
@pytest.mark.parametrize("frame", [0, 3, 10])
def test_cb_area_covers_frame_exactly(name, frame, fixture_path):
    """**位域解读正确性的强证据**：CB 面积之和必须精确等于图像面积。

    若把 `log2CbSize == 0` 的单元误当成 1x1 的 CB，面积会远小于图像；
    若漏掉 CB 起点，面积会不足。只有语义完全正确才能精确相等。
    """
    result = _provider(fixture_path, name).get_blocks(None, frame)
    assert result.ok, result.unavailable_reason_zh
    area = sum(b.width * b.height for b in result.blocks)
    assert area == FRAME_AREA, (
        f"{name} 帧 {frame}: CB 面积和 {area} != 图像面积 {FRAME_AREA}"
        f"（{len(result.blocks)} 个 CB）—— 位域语义可能解错"
    )


@pytest.mark.parametrize("name", ["hevc_basic.h265", "hevc_ctu16.h265"])
def test_cb_blocks_do_not_overlap(name, fixture_path):
    """CB 之间不得重叠 —— 用像素占用图验证。"""
    result = _provider(fixture_path, name).get_blocks(None, 3)
    occupied = bytearray(FRAME_AREA)
    for b in result.blocks:
        for y in range(b.y, b.y + b.height):
            for x in range(b.x, b.x + b.width):
                idx = y * 320 + x
                assert occupied[idx] == 0, f"({x},{y}) 被多个 CB 覆盖"
                occupied[idx] = 1
    assert all(occupied), "存在未被任何 CB 覆盖的像素"


def test_cb_sizes_are_legal_hevc_values(fixture_path):
    """HEVC 的 CB 只能是 8/16/32/64 —— 出现其它值说明位域解错。"""
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 3)
    sizes = {b.width for b in result.blocks} | {b.height for b in result.blocks}
    assert sizes <= {8, 16, 32, 64}, f"非法 CB 尺寸：{sizes}"


def test_decode_cb_grid_skips_interior_units():
    """单元测试：log2CbSize == 0 的项必须被跳过。

    构造一个 2x2 单元的网格，只有 (0,0) 是 CB 起点（16x16），
    其余三个是块内单元 —— 应只产出 1 个 CB。
    """
    # log2CbSize=4 → 16px；其余为 0
    cb_array = [4, 0, 0, 0]
    blocks = _decode_cb_grid(cb_array, width_units=2, unit_size=8, qp_array=None)
    assert len(blocks) == 1
    assert (blocks[0].x, blocks[0].y, blocks[0].size) == (0, 0, 16)


def test_decode_cb_grid_reads_qp_at_origin():
    """QP 从 CB 起点位置取 —— 但 QP 数组每单元都有效（陷阱 2）。"""
    cb_array = [4, 0, 0, 0]
    qp_array = [30, 30, 30, 30]  # set_QPY 填满整块
    blocks = _decode_cb_grid(cb_array, 2, 8, qp_array)
    assert blocks[0].qp == 30


def test_decode_cb_grid_bitfield_extraction():
    """位域各字段的提取位置。"""
    # log2CbSize=3(8px), PartMode=1, PredMode=1(Inter), pcm=1, bypass=1
    raw = 3 | (1 << 3) | (1 << 6) | (1 << 8) | (1 << 9)
    blocks = _decode_cb_grid([raw], 1, 8, None)
    cb = blocks[0]
    assert cb.size == 8
    assert cb.part_mode == 1
    assert cb.pred_mode == 1
    assert cb.pcm is True
    assert cb.bypass is True


# ============================================ QP（补丁验证）


def test_qp_granularity_is_block(fixture_path):
    """打过补丁的库应给出 CU 级 QP —— 与 H.264 同档，不降级。"""
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 3)
    assert result.ok
    assert all(b.qp_granularity is QpGranularity.BLOCK for b in result.blocks)


def test_qp_values_in_hevc_range(fixture_path):
    """HEVC QP 范围 0–51。"""
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 3)
    qps = [b.qp for b in result.blocks if b.qp is not None]
    assert qps
    assert all(0 <= q <= 51 for q in qps), f"越界 QP：{[q for q in qps if not 0<=q<=51]}"


def test_qp_varies_across_blocks(fixture_path):
    """x265 的 AQ 会让 CB 间 QP 不同 —— 全同说明取错了（比如取到了固定值）。"""
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 3)
    qps = {b.qp for b in result.blocks if b.qp is not None}
    assert len(qps) > 1, f"所有 CB 的 QP 相同（{qps}），可能未取到真值"


def test_intra_frame_qp_lower_than_inter(fixture_path):
    """I 帧 QP 通常低于后续 P 帧 —— 码率分配的基本规律，可作合理性检验。"""
    provider = _provider(fixture_path, "hevc_basic.h265")
    first = provider.get_blocks(None, 0)
    later = provider.get_blocks(None, 5)
    if not (first.ok and later.ok):
        pytest.skip("帧不可用")

    def _avg(r):
        qs = [b.qp for b in r.blocks if b.qp is not None]
        return sum(qs) / len(qs) if qs else None

    a, b = _avg(first), _avg(later)
    assert a is not None and b is not None
    assert a < b, f"I 帧均值 {a:.1f} 应低于后续帧 {b:.1f}"


# ============================================ CTU 尺寸


def test_ctu16_limits_cb_size(fixture_path):
    """ctu=16 的流里 CB 不可能超过 16。"""
    result = _provider(fixture_path, "hevc_ctu16.h265").get_blocks(None, 3)
    assert max(b.width for b in result.blocks) <= 16


def test_ctu64_allows_large_cb(fixture_path):
    """ctu=64 的流应出现大于 16 的 CB（否则 CTU 设置没生效）。"""
    result = _provider(fixture_path, "hevc_ctu64.h265").get_blocks(None, 3)
    assert max(b.width for b in result.blocks) > 16


# ============================================ 其它字段


def test_slice_index_populated(fixture_path):
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 3)
    assert all(b.slice_index is not None for b in result.blocks)


def test_multi_slice_detected(fixture_path):
    """多 slice 流应有多个 slice 索引。"""
    result = _provider(fixture_path, "hevc_multi_slice.h265").get_blocks(None, 3)
    indices = {b.slice_index for b in result.blocks}
    assert len(indices) > 1, f"多 slice 流只检出 {indices}"


def test_intra_blocks_have_pred_mode(fixture_path):
    """帧内 CB 应有预测方向（HEVC 为 0–34）。"""
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 0)
    intra = [b for b in result.blocks if b.mb_type.is_intra]
    assert intra
    dirs = [b.intra_pred_mode for b in intra if b.intra_pred_mode is not None]
    assert dirs
    assert all(0 <= d <= 34 for d in dirs), f"非法帧内方向：{set(dirs)}"


def test_inter_blocks_have_motion_vectors(fixture_path):
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 3)
    inter = [b for b in result.blocks if b.mb_type is MbType.INTER_16X16]
    if not inter:
        pytest.skip("该帧无帧间 CB")
    assert any(b.motion_vectors for b in inter)


def test_motion_vectors_carry_ref_poc(fixture_path):
    """libde265 给的是 refPOC 而非 ref_idx —— 如实记录（章程 I.1）。"""
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 3)
    mvs = [mv for b in result.blocks for mv in b.motion_vectors]
    assert mvs
    assert all(mv.ref_poc is not None for mv in mvs)
    assert all(mv.ref_idx is None for mv in mvs), "libde265 不提供 ref_idx，应为 None"


def test_intra_blocks_have_no_motion_vectors(fixture_path):
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 0)
    for b in result.blocks:
        if b.mb_type.is_intra:
            assert not b.motion_vectors, f"帧内 CB ({b.x},{b.y}) 不应有 MV"


def test_source_is_libde265(fixture_path):
    """来源标识必须准确（章程 I.2）。"""
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 3)
    assert result.source is SourceKind.LIBDE265
    assert all(b.source is SourceKind.LIBDE265 for b in result.blocks)


# ============================================ 降级与鲁棒


def test_out_of_range_frame_returns_unavailable(fixture_path):
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 9999)
    assert not result.ok
    assert result.blocks == ()
    assert result.unavailable_reason_zh


@pytest.mark.parametrize(
    "name", ["hevc_corrupt_truncated.h265", "hevc_corrupt_bitflip.h265"]
)
def test_corrupt_stream_does_not_crash(name, fixture_path):
    """坏流不崩溃（章程 II.1）。"""
    provider = _provider(fixture_path, name)
    for frame in (0, 3, 10):
        provider.get_blocks(None, frame)  # 不应抛异常


def test_single_frame_stream(fixture_path):
    result = _provider(fixture_path, "hevc_single_frame.h265").get_blocks(None, 0)
    assert result.ok
    assert sum(b.width * b.height for b in result.blocks) == FRAME_AREA


def test_missing_library_degrades_gracefully(fixture_path, tmp_path):
    """库路径错误时返回 unavailable 而非抛异常（章程 IV.2）。"""
    provider = Libde265BlockDataProvider(
        fixture_path("hevc_basic.h265"),
        library_path=tmp_path / "nonexistent.dylib",
    )
    result = provider.get_blocks(None, 0)
    assert not result.ok
    assert result.availability is AvailabilityState.UNAVAILABLE_TOOL_MISSING


def test_block_at_hit_testing(fixture_path):
    """坐标反查 CB —— CB 尺寸可变，不能按固定网格算。"""
    result = _provider(fixture_path, "hevc_basic.h265").get_blocks(None, 3)
    block = result.block_at(100, 100)
    assert block is not None
    assert block.x <= 100 < block.x + block.width
    assert block.y <= 100 < block.y + block.height
    assert result.block_at(-1, 0) is None
    assert result.block_at(99999, 0) is None
