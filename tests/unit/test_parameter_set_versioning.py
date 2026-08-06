"""参数集版本管理（T052、FR-012）。

核心场景：同一 ps_id 被重定义时，帧必须关联到**它实际使用的那个版本**，
而不是最新版本。这是 edge_multi_sps.h264 要覆盖的边界情形。
"""

from __future__ import annotations

from video_analyzer.syntax.h264.activation import ParameterSetStore
from video_analyzer.syntax.h264.parser import parse_stream
from video_analyzer.syntax.h264.sps import parse_sps
from video_analyzer.syntax.nal_scanner import scan


def _sps_from(path, occurrence: int = 0):
    data = path.read_bytes()
    nals = [n for n in scan(data) if n.nal_type == 7]
    nal = nals[occurrence]
    return parse_sps(nal.rbsp_body(data), (nal.payload_offset + 1) * 8)


def test_repeated_identical_sps_does_not_bump_version(fixture_path):
    """流中反复重发同一个 SPS 是常规做法，不应算作重定义。"""
    result = parse_stream(fixture_path("basic.h264").read_bytes())
    # basic.h264 有 4 个 SPS NAL（每 GOP 一个），但内容相同
    sps_nal_count = sum(1 for n in result.nals if n.nal_type == 7)
    assert sps_nal_count == 4, f"预期 4 个 SPS NAL，实际 {sps_nal_count}"
    assert result.store.sps_count == 1, "内容相同的重发 SPS 被误判为重定义"
    assert not result.store.has_redefinition()


def test_different_sps_same_id_bumps_version(fixture_path):
    """edge_multi_sps.h264：两个不同分辨率的 SPS 共用 id=0。"""
    result = parse_stream(fixture_path("edge_multi_sps.h264").read_bytes())
    assert result.store.sps_count == 2, (
        f"预期 2 个 SPS 版本，实际 {result.store.sps_count}"
    )
    assert result.store.has_redefinition()
    assert (0, 1) in result.store.sps_versions
    assert (0, 2) in result.store.sps_versions

    v1 = result.store.sps_versions[(0, 1)]
    v2 = result.store.sps_versions[(0, 2)]
    assert (v1.width, v1.height) == (320, 240)
    assert (v2.width, v2.height) == (640, 480)


def test_slices_reference_correct_sps_version(fixture_path):
    """**关键断言**：前半段的 slice 必须指向 v1，后半段指向 v2。

    若实现只按 id 索引，所有 slice 都会指向 v2，
    导致前 30 帧的宏块几何全错（320x240 被当成 640x480）。
    """
    result = parse_stream(fixture_path("edge_multi_sps.h264").read_bytes())
    versions = [s.sps_key[1] for s in result.slices]
    assert set(versions) == {1, 2}, f"slice 只引用了版本 {set(versions)}"

    # 版本切换应恰好发生一次，且 v1 在前
    switch_points = [
        i for i in range(1, len(versions)) if versions[i] != versions[i - 1]
    ]
    assert len(switch_points) == 1, f"版本切换了 {len(switch_points)} 次"
    assert versions[0] == 1
    assert versions[-1] == 2


def test_sps_key_geometry_consistency(fixture_path):
    """每个 slice 关联的 SPS 的几何须与该 slice 所在段落一致。"""
    result = parse_stream(fixture_path("edge_multi_sps.h264").read_bytes())
    for s in result.slices:
        sps = result.store.sps_versions[s.sps_key]
        # first_mb_in_slice 不可能超出该 SPS 声明的宏块总数
        assert s.header.first_mb_in_slice < sps.mb_count, (
            f"slice(first_mb={s.header.first_mb_in_slice}) 关联到了 "
            f"错误的 SPS 版本 {s.sps_key}（mb_count={sps.mb_count}）"
        )


# ------------------------------------------------- store 单元行为


def test_store_returns_same_key_for_identical_content(fixture_path):
    store = ParameterSetStore()
    sps = _sps_from(fixture_path("basic.h264"))
    k1 = store.add_sps(sps, nal_index=0)
    k2 = store.add_sps(sps, nal_index=10)
    assert k1 == k2 == (0, 1)
    assert store.sps_count == 1


def test_store_active_returns_latest(fixture_path):
    store = ParameterSetStore()
    a = _sps_from(fixture_path("edge_multi_sps.h264"), 0)
    b = _sps_from(fixture_path("edge_multi_sps.h264"), 2)
    store.add_sps(a, 0)
    if [(n, v) for n, v, _ in a.root.leaf_rbsp_triples()] == [
        (n, v) for n, v, _ in b.root.leaf_rbsp_triples()
    ]:
        # 两个 SPS 内容相同则跳过（fixture 结构变化时的保护）
        return
    key, active = store.add_sps(b, 5), store.active_sps(0)
    assert key == (0, 2)
    assert active is not None
    assert active[0] == (0, 2)


def test_store_resolve_missing_pps_returns_none():
    store = ParameterSetStore()
    assert store.resolve_for_slice(0) is None


def test_store_resolve_missing_sps_returns_none(fixture_path):
    """PPS 存在但它引用的 SPS 不存在 —— 也要返回 None。"""
    from video_analyzer.syntax.h264.pps import parse_pps

    data = fixture_path("basic.h264").read_bytes()
    pps_nal = next(n for n in scan(data) if n.nal_type == 8)
    pps = parse_pps(pps_nal.rbsp_body(data), (pps_nal.payload_offset + 1) * 8)

    store = ParameterSetStore()
    store.add_pps(pps, 0)  # 只加 PPS，不加 SPS
    assert store.resolve_for_slice(pps.pic_parameter_set_id) is None


def test_store_tracks_nal_index(fixture_path):
    """记录参数集首次出现的 NAL 序号，供 UI 跳转定位。"""
    store = ParameterSetStore()
    sps = _sps_from(fixture_path("basic.h264"))
    key = store.add_sps(sps, nal_index=7)
    assert store.sps_nal_index[key] == 7
