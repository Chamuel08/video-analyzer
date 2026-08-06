"""SC-007：逐块数值与来源数据一致（T096）。

比对对象是 FFmpeg side data 的原始字节 —— 我们的 BlockInfo 必须
逐字段还原它，不允许有换算错误或字段错位。

**这是章程 I 在逐块层的保证**：MV 箭头画在哪、QP 热力图什么颜色，
全取决于这一步的正确性。错了不会崩溃，只会静默误导用户。
"""

from __future__ import annotations

import numpy as np
import pytest

from video_analyzer.adapters.ffmpeg.blockdata import (
    BLOCK_DTYPE,
    MV_DTYPE,
    FfmpegBlockDataProvider,
    _parse_enc_params,
    pyav_available,
)
from video_analyzer.models.enums import AvailabilityState, QpGranularity

pytestmark = [
    pytest.mark.needs_ffmpeg,
    pytest.mark.skipif(not pyav_available(), reason="需要 PyAV"),
]

SAMPLE_FRAMES = [0, 1, 3, 7, 15, 30]


def _raw_side_data(path, frame_number: int):
    """直接从 PyAV 取原始 side data，作为比对基准。"""
    import av
    from av.codec.context import Flags2

    container = av.open(str(path))
    try:
        stream = container.streams.video[0]
        ctx = stream.codec_context
        ctx.flags2 |= Flags2.export_mvs
        ctx.options = {"export_side_data": "venc_params"}
        for i, frame in enumerate(container.decode(stream)):
            if i != frame_number:
                continue
            enc = mvs = None
            for sd in frame.side_data:
                name = str(sd.type).upper()
                if "ENC_PARAMS" in name:
                    enc = _parse_enc_params(bytes(sd))
                elif "MOTION_VECTORS" in name:
                    mvs = np.frombuffer(bytes(sd), dtype=MV_DTYPE)
            return enc, mvs
    finally:
        container.close()
    return None, None


# ------------------------------------------------------- QP 保真度


@pytest.mark.parametrize("frame_no", SAMPLE_FRAMES)
def test_block_qp_matches_side_data(frame_no, fixture_path):
    """每个宏块的 QP 必须等于 par.qp + block.delta_qp。"""
    path = fixture_path("basic.h264")
    (qp_base, raw_blocks), _ = _raw_side_data(path, frame_no)

    provider = FfmpegBlockDataProvider(path)
    result = provider.get_blocks(None, frame_no)
    assert result.ok, result.unavailable_reason_zh
    assert len(result.blocks) == len(raw_blocks)

    diffs = []
    for ours, raw in zip(result.blocks, raw_blocks):
        expected = qp_base + int(raw["delta_qp"])
        if ours.qp != expected:
            diffs.append(f"({ours.x},{ours.y}): ours={ours.qp} expected={expected}")
    assert not diffs, f"帧 {frame_no} QP 不一致 {len(diffs)} 处：{diffs[:5]}"


@pytest.mark.parametrize("frame_no", SAMPLE_FRAMES)
def test_block_geometry_matches_side_data(frame_no, fixture_path):
    """坐标与尺寸必须与 side data 一致（错位会让叠加层整体偏移）。"""
    path = fixture_path("basic.h264")
    (_, raw_blocks), _ = _raw_side_data(path, frame_no)
    result = FfmpegBlockDataProvider(path).get_blocks(None, frame_no)

    for ours, raw in zip(result.blocks, raw_blocks):
        assert (ours.x, ours.y) == (int(raw["src_x"]), int(raw["src_y"]))
        assert (ours.width, ours.height) == (int(raw["w"]), int(raw["h"]))


def test_qp_granularity_is_block_not_slice(fixture_path):
    """章程 I：块级 QP 必须标 BLOCK，不能伪装也不能低报。

    T087 spike 已确认 h264dec 填的是逐宏块 qscale_table 值，
    故这里必须是 BLOCK。若某天 FFmpeg 改成只给 slice 级，
    这条测试会失败，提醒我们改标注而非继续声称块级。
    """
    result = FfmpegBlockDataProvider(fixture_path("basic.h264")).get_blocks(None, 1)
    assert result.ok
    assert all(b.qp_granularity is QpGranularity.BLOCK for b in result.blocks)


def test_qp_within_h264_range(fixture_path):
    """QP 必须在 H.264 合法范围 0–51 内。"""
    result = FfmpegBlockDataProvider(fixture_path("basic.h264")).get_blocks(None, 0)
    for b in result.blocks:
        assert b.qp is not None
        assert 0 <= b.qp <= 51, f"QP {b.qp} 越界 @({b.x},{b.y})"


# ------------------------------------------------------- MV 保真度


@pytest.mark.parametrize("frame_no", [1, 3, 7, 16])
def test_motion_vector_values_match_side_data(frame_no, fixture_path):
    """MV 分量必须与 AVMotionVector 一致（含符号与 1/4 像素单位）。"""
    path = fixture_path("basic.h264")
    _, raw_mvs = _raw_side_data(path, frame_no)
    if raw_mvs is None or not len(raw_mvs):
        pytest.skip(f"帧 {frame_no} 无 MV side data")

    result = FfmpegBlockDataProvider(path).get_blocks(None, frame_no)
    assert result.ok

    ours = [mv for b in result.blocks for mv in b.motion_vectors]
    assert len(ours) == len(raw_mvs), (
        f"MV 数量不一致：ours={len(ours)} raw={len(raw_mvs)}"
    )

    # 按 (dst 坐标, 分量) 建集合比对 —— 顺序可能不同
    raw_set = {
        (
            int(m["dst_x"]),
            int(m["dst_y"]),
            int(m["motion_x"]),
            int(m["motion_y"]),
            int(m["w"]),
            int(m["h"]),
        )
        for m in raw_mvs
    }
    our_set = {
        (
            mv.part_x + mv.part_w // 2,
            mv.part_y + mv.part_h // 2,
            mv.mv_x,
            mv.mv_y,
            mv.part_w,
            mv.part_h,
        )
        for mv in ours
    }
    assert our_set == raw_set, (
        f"帧 {frame_no} MV 不一致，仅我们有 {len(our_set - raw_set)} 个，"
        f"仅原始有 {len(raw_set - our_set)} 个"
    )


def test_mv_quarter_pixel_conversion(fixture_path):
    """mv_x 存 1/4 像素整数，pixel_dx 是它除以 4。"""
    result = FfmpegBlockDataProvider(fixture_path("basic.h264")).get_blocks(None, 3)
    mvs = [mv for b in result.blocks for mv in b.motion_vectors]
    assert mvs
    for mv in mvs[:50]:
        assert mv.pixel_dx == pytest.approx(mv.mv_x / 4.0)
        assert mv.pixel_dy == pytest.approx(mv.mv_y / 4.0)


def test_mv_list_index_derived_from_source(fixture_path):
    """AVMotionVector.source 负值=前向(L0)，正值=后向(L1)。"""
    path = fixture_path("basic.h264")
    _, raw_mvs = _raw_side_data(path, 3)
    result = FfmpegBlockDataProvider(path).get_blocks(None, 3)
    ours = [mv for b in result.blocks for mv in b.motion_vectors]

    expected_l0 = sum(1 for m in raw_mvs if int(m["source"]) < 0)
    actual_l0 = sum(1 for mv in ours if mv.list_idx == 0)
    assert actual_l0 == expected_l0


def test_motion_scale_is_four(fixture_path):
    """H.264 的 motion_scale 恒为 4 —— 若变了则 1/4 像素假设不成立。"""
    _, raw_mvs = _raw_side_data(fixture_path("basic.h264"), 3)
    assert raw_mvs is not None and len(raw_mvs)
    assert set(int(m["motion_scale"]) for m in raw_mvs) == {4}


# ------------------------------------------------- 结构与不可用路径


def test_block_grid_matches_sps(fixture_path):
    """宏块网格必须与 SPS 声明的一致。"""
    import tempfile
    from pathlib import Path

    from video_analyzer.core.session import AnalysisSession

    s = AnalysisSession.open(
        fixture_path("basic.h264"), es_out=Path(tempfile.mkdtemp()) / "e.h264"
    )
    s.build_index()
    sps = next(iter(s.require_index().parse_result.store.sps_versions.values()))
    blocks = s.blocks(0)
    assert blocks.mb_width == sps.pic_width_in_mbs
    assert blocks.mb_height == sps.height_in_mbs
    assert len(blocks.blocks) == sps.mb_count


def test_unavailable_returns_empty_blocks(tmp_path):
    """FR-031：不可用时 blocks 为空，不返回推测数据。"""
    provider = FfmpegBlockDataProvider(tmp_path / "nonexistent.h264")
    result = provider.get_blocks(None, 0)
    assert not result.ok
    assert result.blocks == ()
    assert result.unavailable_reason_zh


def test_out_of_range_frame_is_unavailable(fixture_path):
    result = FfmpegBlockDataProvider(fixture_path("basic.h264")).get_blocks(None, 9999)
    assert not result.ok
    assert result.blocks == ()


def test_block_at_hit_testing(fixture_path):
    """坐标反算宏块索引（FR-030 的命中方式）。"""
    result = FfmpegBlockDataProvider(fixture_path("basic.h264")).get_blocks(None, 0)
    b = result.block_at(100, 100)
    assert b is not None
    assert b.x == 96 and b.y == 96  # 100 // 16 * 16
    assert result.block_at(-1, 0) is None
    assert result.block_at(99999, 0) is None


def test_dtype_sizes_match_c_structs():
    """dtype 布局必须与 C 结构一致 —— 否则解析出的全是垃圾。

    期望值由 C 编译器实测确认（darwin/arm64）：

        AVVideoBlockParams: 5 个 int32 无填充 → 20 字节
        AVMotionVector: uint64 flags 强制 8 字节对齐 → 40 字节
            offsetof(flags)=16, motion_x=24, motion_scale=32

    比对字段偏移而非只比总大小 —— 总大小对但字段错位同样会读出垃圾。
    """
    assert BLOCK_DTYPE.itemsize == 20
    assert MV_DTYPE.itemsize == 40
    offsets = {name: MV_DTYPE.fields[name][1] for name in MV_DTYPE.names}
    assert offsets["source"] == 0
    assert offsets["flags"] == 16
    assert offsets["motion_x"] == 24
    assert offsets["motion_y"] == 28
    assert offsets["motion_scale"] == 32
