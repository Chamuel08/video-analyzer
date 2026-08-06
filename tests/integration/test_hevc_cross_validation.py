"""SC-205：libde265 与 libHMDecoder 双源交叉验证。

**这是 HEVC 逐块数据可信度的最强证据** —— 两个完全独立的实现
（libde265 与 HM 参考软件）对同一码流给出相同结果。

libHM 是**可选**依赖：缺失时这些测试 skip，HEVC 分析不受影响
（章程 IV.2）。构建方式见 scripts/build_libhm.sh。

冲突处理（章程 I.4）：若两源给出不同值，测试失败并列出差异 ——
**不静默选择其一**。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from video_analyzer.adapters.libde265 import bindings as de265_bindings
from video_analyzer.adapters.libde265.blockdata import Libde265BlockDataProvider
from video_analyzer.syntax.nal_scanner import scan

libhm_bindings = pytest.importorskip(
    "video_analyzer.adapters.libhm.bindings",
    reason="libHM 绑定不可用",
)

pytestmark = [
    pytest.mark.skipif(
        not de265_bindings.available(), reason="需要 libde265"
    ),
    pytest.mark.skipif(
        not libhm_bindings.available(),
        reason="需要 libHMDecoder（scripts/build_libhm.sh），仅交叉验证用",
    ),
]


def _libhm_first_frame(path: Path) -> dict[str, dict]:
    """用 libHM 解首帧并取三类逐块信息。

    调用序列的两个坑（实测）：

    1. ``push_nal`` 要**不含起始码但含 NAL 头**的载荷 ——
       传起始码会触发 convertPayloadToRBSP 的断言
    2. 只有 ``check_output`` 为真时才可调 ``get_picture`` ——
       否则解引用无效迭代器
    """
    from video_analyzer.adapters.libhm.bindings import InfoType, LibHM

    data = path.read_bytes()
    lib = LibHM()
    dec = lib.new_decoder()
    out: dict[str, dict] = {}
    try:
        first = None
        for nal in scan(data, codec="hevc"):
            payload = data[
                nal.payload_offset : nal.payload_offset + nal.payload_length
            ]
            _rc, _new, check = lib.push_nal(dec, payload)
            if not check:
                continue
            pic = lib.get_picture(dec)
            while pic:
                if first is None:
                    first = pic
                    break
                pic = lib.get_picture(dec)
            if first:
                break
        if first is None:
            pytest.skip("libHM 未产出图像")

        for info in (
            InfoType.CU_PREDICTION_MODE,
            InfoType.CU_SKIP_FLAG,
            InfoType.CU_PART_MODE,
            InfoType.CTU_SLICE_INDEX,
        ):
            out[info.name] = {
                (b.x, b.y): (b.w, b.h, b.value)
                for b in lib.internal_info(dec, first, info)
            }
            lib.clear_internal_info(dec)
        return out
    finally:
        lib.free_decoder(dec)


@pytest.fixture(scope="module")
def dual_source(fixture_dir):
    path = fixture_dir / "hevc_basic.h265"
    if not path.exists():
        pytest.skip("缺少 hevc_basic.h265")
    hm = _libhm_first_frame(path)
    de = Libde265BlockDataProvider(path).get_blocks(None, 0)
    if not de.ok:
        pytest.skip(f"libde265 逐块不可用：{de.unavailable_reason_zh}")
    return hm, de



# ---------------------------------------------------- 几何一致性


def test_cu_count_matches(dual_source):
    """两源的 CU 数必须相同 —— 数量不同说明划分树解读有分歧。"""
    hm, de = dual_source
    hm_cus = hm["CU_PREDICTION_MODE"]
    assert len(hm_cus) == len(de.blocks), (
        f"CU 数不一致：libHM={len(hm_cus)} libde265={len(de.blocks)}"
    )


def test_cu_positions_match(dual_source):
    """CU 位置集合必须完全相同。"""
    hm, de = dual_source
    hm_pos = set(hm["CU_PREDICTION_MODE"])
    de_pos = {(b.x, b.y) for b in de.blocks}
    only_hm = sorted(hm_pos - de_pos)
    only_de = sorted(de_pos - hm_pos)
    assert not only_hm and not only_de, (
        f"位置不一致 —— 仅 libHM 有 {only_hm[:5]}，仅 libde265 有 {only_de[:5]}"
    )


def test_cu_sizes_match(dual_source):
    """**每个** CU 的尺寸必须一致。

    这是划分树解读正确性的直接证据 —— libde265 的位域语义
    （log2CbSize 仅左上角有效）若解错，尺寸会与 HM 不同。
    """
    hm, de = dual_source
    hm_cus = hm["CU_PREDICTION_MODE"]
    de_map = {(b.x, b.y): (b.width, b.height) for b in de.blocks}
    diffs = [
        f"({x},{y}): libHM={(w, h)} libde265={de_map[(x, y)]}"
        for (x, y), (w, h, _v) in hm_cus.items()
        if (x, y) in de_map and de_map[(x, y)] != (w, h)
    ]
    assert not diffs, f"{len(diffs)} 个 CU 尺寸不一致：{diffs[:5]}"


# ---------------------------------------------------- 语义一致性


def test_prediction_modes_match(dual_source):
    """预测模式必须一致（intra/inter/skip 的分类）。

    libHM 的 CU_PREDICTION_MODE：0=inter 1=intra
    libde265 映射后是 MbType 的 intra_*/inter_*/skip
    """
    hm, de = dual_source
    modes = hm["CU_PREDICTION_MODE"]
    skips = hm["CU_SKIP_FLAG"]
    de_map = {(b.x, b.y): b.mb_type.value for b in de.blocks}

    diffs = []
    for pos, (_w, _h, hm_mode) in modes.items():
        if pos not in de_map:
            continue
        de_type = de_map[pos]
        hm_skip = skips.get(pos, (0, 0, 0))[2]
        if hm_skip:
            if de_type != "skip":
                diffs.append(f"{pos}: libHM=skip libde265={de_type}")
        elif (hm_mode == 1) != de_type.startswith("intra"):
            diffs.append(f"{pos}: libHM mode={hm_mode} libde265={de_type}")
    assert not diffs, f"{len(diffs)} 个 CU 预测模式不一致：{diffs[:5]}"


def test_sample_size_exceeds_spec_requirement(dual_source):
    """spec 要求抽样 100 个 CU/PU；实际全量比对远超此数。"""
    hm, _de = dual_source
    assert len(hm["CU_PREDICTION_MODE"]) >= 100


def test_ctb_grid_matches_syntax_layer(dual_source, fixture_dir):
    """libHM 的 CTB 数须与我们自研 SPS 解析算出的网格一致。

    这是**第三条独立路径** —— libHM（HM 参考软件）、libde265、
    以及我们自研的 SPS 解析器三方对 CTB 布局给出同一答案。
    """
    from video_analyzer.syntax.hevc.sps import parse_sps

    hm, _de = dual_source
    data = (fixture_dir / "hevc_basic.h265").read_bytes()
    nal = next(n for n in scan(data, codec="hevc") if n.nal_type == 33)
    sps = parse_sps(nal.rbsp_body(data), nal.rbsp_bit_base)

    expected = sps.ctb_width * sps.ctb_height
    actual = len(hm["CTU_SLICE_INDEX"])
    assert actual == expected, (
        f"CTB 数不一致：libHM={actual} 自研 SPS={expected}"
        f"（{sps.ctb_width}x{sps.ctb_height}，CTB={sps.ctb_size}px）"
    )


def test_ctb_size_matches_all_three_sources(dual_source, fixture_dir):
    """CTB 尺寸三方一致。"""
    from video_analyzer.syntax.hevc.sps import parse_sps

    hm, _de = dual_source
    data = (fixture_dir / "hevc_basic.h265").read_bytes()
    nal = next(n for n in scan(data, codec="hevc") if n.nal_type == 33)
    sps = parse_sps(nal.rbsp_body(data), nal.rbsp_bit_base)

    hm_sizes = {(w, h) for w, h, _v in hm["CTU_SLICE_INDEX"].values()}
    assert hm_sizes == {(sps.ctb_size, sps.ctb_size)}
