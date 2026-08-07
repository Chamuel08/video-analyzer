"""libaom inspect 逐块链路验证（v0.3 P4、SC-303）。

`adapters/libaom/` 先前一行未测。这组测试覆盖三件事：

1. OBU → IVF 封装正确（inspect 只吃 IVF，见 research §2）
2. 逐块数据与 inspect 原始 JSON 一致（不是自证 —— 直接调 inspect 比对）
3. inspect 缺失时降级为 unavailable 而非崩溃（章程 IV.2）
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import pytest

from video_analyzer.models.enums import AvailabilityState, SourceKind

pytestmark = pytest.mark.needs_ffmpeg

from video_analyzer.adapters.libaom import blockdata as bd  # noqa: E402
from video_analyzer.adapters.libaom.ivf import (  # noqa: E402
    IVF_HEADER_SIZE,
    is_ivf,
    obu_stream_to_ivf,
)

WIDTH, HEIGHT = 320, 240

requires_inspect = pytest.mark.skipif(
    not bd.available(), reason="vendor/libaom/inspect 未构建（scripts/build_libaom.sh）"
)


# ============================================ IVF 封装


def test_ivf_wrapping_produces_valid_container(fixture_path, tmp_path):
    """封出来的必须是合法 IVF —— 这是 inspect 能读的前提。"""
    out = tmp_path / "wrapped.ivf"
    obu_stream_to_ivf(
        fixture_path("av1_basic.obu").read_bytes(), out,
        width=WIDTH, height=HEIGHT,
    )
    data = out.read_bytes()
    assert is_ivf(data), "封装结果不是 IVF"
    assert len(data) > IVF_HEADER_SIZE, "只有头没有帧"


def test_ivf_wrapping_is_readable_by_ffmpeg(fixture_path, tmp_path):
    """外部工具须能解出正确帧数与分辨率 —— 比自己校验头字节更有力。"""
    out = tmp_path / "wrapped.ivf"
    obu_stream_to_ivf(
        fixture_path("av1_basic.obu").read_bytes(), out,
        width=WIDTH, height=HEIGHT,
    )
    proc = subprocess.run(
        ["ffprobe", "-hide_banner", "-loglevel", "error", "-show_streams",
         "-count_frames", "-print_format", "json", str(out)],
        capture_output=True, text=True, check=True,
    )
    stream = json.loads(proc.stdout)["streams"][0]
    assert stream["codec_name"] == "av1"
    assert (stream["width"], stream["height"]) == (WIDTH, HEIGHT)
    assert int(stream["nb_read_frames"]) == 30


# ============================================ 逐块提取（SC-303）


@requires_inspect
def test_get_blocks_returns_available_set(fixture_path):
    provider = bd.LibaomBlockDataProvider(
        fixture_path("av1_basic.obu"), width=WIDTH, height=HEIGHT
    )
    result = provider.get_blocks(None, 0)
    assert result.availability is AvailabilityState.AVAILABLE
    assert result.blocks, "首帧应有块数据"
    assert result.source is SourceKind.LIBAOM_INSPECT


@requires_inspect
def test_grid_matches_mi_size_from_inspect(fixture_path):
    """网格须由 inspect 的 config.MI_SIZE 决定，不得硬编码。

    320x240 / MI_SIZE=4 → 80x60（research §3 实测值）。
    """
    provider = bd.LibaomBlockDataProvider(
        fixture_path("av1_basic.obu"), width=WIDTH, height=HEIGHT
    )
    result = provider.get_blocks(None, 0)
    assert (result.mb_width, result.mb_height) == (80, 60)
    assert result.block_size == 4, "block_size 应为 MI_SIZE"


@requires_inspect
def test_qp_equals_base_q_plus_delta_from_raw_inspect(fixture_path, tmp_path):
    """QP 须等于 inspect 的 baseQIndex + delta_q —— 与原始输出对账。

    实测 av1_basic 首帧首块：baseQIndex=66、delta_q=50 → qp=116。
    该流的 deltaQPresentFlag=1，故 delta_q 确实参与。
    注意这是 AV1 的 q_index（0–255），不是 H.264 的 QP（0–51）。
    """
    raw = _raw_inspect_first_frame(fixture_path("av1_basic.obu"), tmp_path)
    expected = raw["baseQIndex"] + raw["delta_q"][0][0]

    provider = bd.LibaomBlockDataProvider(
        fixture_path("av1_basic.obu"), width=WIDTH, height=HEIGHT
    )
    first = provider.get_blocks(None, 0).blocks[0]
    assert first.qp == expected, (
        f"qp={first.qp}，inspect 原始值算得 {expected}"
    )


@requires_inspect
def test_key_frame_blocks_are_intra(fixture_path):
    """关键帧不应出现帧间块 —— 出现即枚举映射读错了。"""
    provider = bd.LibaomBlockDataProvider(
        fixture_path("av1_basic.obu"), width=WIDTH, height=HEIGHT
    )
    result = provider.get_blocks(None, 0)
    inter = [b for b in result.blocks if b.motion_vectors]
    assert not inter, f"关键帧出现 {len(inter)} 个带 MV 的块"


@requires_inspect
def test_blocks_stay_within_frame_bounds(fixture_path):
    """块坐标不得越界 —— 越界说明行列序颠倒（research §3 提示 [row][col]）。"""
    provider = bd.LibaomBlockDataProvider(
        fixture_path("av1_basic.obu"), width=WIDTH, height=HEIGHT
    )
    for b in provider.get_blocks(None, 0).blocks:
        assert 0 <= b.x < WIDTH, f"x={b.x} 越界（宽 {WIDTH}）"
        assert 0 <= b.y < HEIGHT, f"y={b.y} 越界（高 {HEIGHT}）"


@requires_inspect
def test_inter_frame_has_motion_vectors(fixture_path):
    """帧间帧应有 MV —— 全无则 motionVectors 层没读到。"""
    provider = bd.LibaomBlockDataProvider(
        fixture_path("av1_basic.obu"), width=WIDTH, height=HEIGHT
    )
    for frame_no in (1, 2, 3):
        result = provider.get_blocks(None, frame_no)
        if result.availability is not AvailabilityState.AVAILABLE:
            continue
        if any(b.motion_vectors for b in result.blocks):
            return
    pytest.fail("前 4 帧均无运动矢量，motionVectors 层可能未接上")


@requires_inspect
def test_out_of_range_frame_is_unavailable_not_error(fixture_path):
    """越界帧号须返回 unavailable，不得抛异常（章程 I.1）。"""
    provider = bd.LibaomBlockDataProvider(
        fixture_path("av1_basic.obu"), width=WIDTH, height=HEIGHT
    )
    result = provider.get_blocks(None, 9999)
    assert result.availability is not AvailabilityState.AVAILABLE
    assert not result.blocks


# ============================================ 降级（章程 IV.2）


def test_missing_inspect_degrades_to_unavailable(fixture_path, monkeypatch):
    """inspect 缺失时须报 tool_missing，而不是崩溃。

    这是章程 IV.2 的实质：外部工具缺失只影响逐块叠加，
    语法层与工具识别照常可用。
    """
    def _no_inspect(path=None):
        raise bd.InspectUnavailable("测试：假装 inspect 不存在")

    monkeypatch.setattr(bd, "find_inspect", _no_inspect)

    provider = bd.LibaomBlockDataProvider(
        fixture_path("av1_basic.obu"), width=WIDTH, height=HEIGHT
    )
    result = provider.get_blocks(None, 0)
    assert result.availability is AvailabilityState.UNAVAILABLE_TOOL_MISSING
    assert not result.blocks


def test_provider_satisfies_block_data_protocol(fixture_path):
    """须满足与 FFmpeg/libde265 相同的协议（SC-206）。"""
    from video_analyzer.adapters.base import BlockDataProvider

    provider = bd.LibaomBlockDataProvider(
        fixture_path("av1_basic.obu"), width=WIDTH, height=HEIGHT
    )
    assert isinstance(provider, BlockDataProvider)
    assert provider.codec == "av1"


def test_missing_dimensions_does_not_crash(fixture_path):
    """尺寸未知时（序列头没解出）须降级而非抛异常。

    session.py 在取不到序列头时会传 width=height=None。
    """
    provider = bd.LibaomBlockDataProvider(
        fixture_path("av1_basic.obu"), width=None, height=None
    )
    result = provider.get_blocks(None, 0)
    assert result is not None  # 不得抛


# ============================================ 辅助


def _raw_inspect_first_frame(obu_path: Path, tmp_path: Path) -> dict:
    """直接调 inspect 取首帧原始 JSON，作为对账基准。"""
    ivf = tmp_path / "raw.ivf"
    obu_stream_to_ivf(obu_path.read_bytes(), ivf, width=WIDTH, height=HEIGHT)
    proc = subprocess.run(
        [str(bd.find_inspect()), "--limit=1", "-bs", "-dq", "-m", str(ivf)],
        capture_output=True, text=True, check=False,
    )
    text = proc.stdout
    start = text.index("{")
    depth = 0
    for i, ch in enumerate(text[start:], start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise AssertionError("inspect 输出中找不到完整 JSON 对象")
