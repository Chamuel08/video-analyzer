"""CSV 与 YUView **真实解析器**的规则一致（T117 的可自动化部分）。

与 `test_yuview_csv_ordering.py` 的区别是**依据的来源**：
那个测试照 `contracts/yuview-stats-csv.md`（我们自己写的文档）推导，
本测试的规则逐条取自 YUView 的
`YUViewLib/src/statistics/StatisticsFileCSV.cpp`（v2.14，2023-09）。

⚠️ **这仍不等于「在 YUView 里加载成功」** —— T117 要求人眼确认叠加
显示正确，那需要 GUI 交互，无法自动化。本测试只能保证
「不会因格式不符而被解析器拒绝或读错列」，把人工验证的风险面缩小。

从源码提取的硬规则（行号为 v2.14）：

* 列布局 `:275-306`：poc=0, x=1, y=2, w=3, h=4, typeID=5, 值从 6 起
* **列数决定语义** `:292-303`：7 列=标量、8 列=向量、10 列=线段。
  9 列会让 `rowItemList[9]` 越界 —— 故任何类型都不得产出 9 列
* `%;seq-specs` `:480-491`：至少 7 列（它读到 `f[6]` 取帧率）
* `(poc, typeID)` 的行必须连续 `:124-128`：解析器按此记录文件偏移，
  同一组分散在多处会让后出现的那些被丢弃
"""

from __future__ import annotations

import collections
from pathlib import Path

import pytest

pytestmark = pytest.mark.needs_ffmpeg

# 列数 → YUView 的语义（源码 :292-303）
VALID_COLUMN_COUNTS = {7, 8, 10}


def _export(fixture_path, tmp_path, name: str) -> Path:
    from video_analyzer.core.session import AnalysisSession
    from video_analyzer.export.yuview_csv import write_csv

    s = AnalysisSession.open(
        fixture_path(name), es_out=tmp_path / f"es{Path(name).suffix}"
    )
    s.build_index()
    out = tmp_path / f"{Path(name).stem}_stats.csv"
    # 只导前 5 帧 —— 规则是逐行的，全流 30 万行不带来额外覆盖
    return write_csv(s, out, frames=[0, 1, 2, 3, 4])


def _parse(csv: Path):
    """按 YUView 的方式切分：类型声明 + 数据行。"""
    types: dict[int, str] = {}
    rows: list[list[str]] = []
    seq: list[str] | None = None
    for line in csv.read_text().splitlines():
        if not line:
            continue
        f = line.split(";")
        if f[0].startswith("%"):
            if len(f) > 1 and f[1] == "type":
                types[int(f[2])] = f[3]
            elif len(f) > 1 and f[1] == "seq-specs":
                seq = f
            continue
        rows.append(f)
    return types, rows, seq


def test_seq_specs_has_enough_columns(fixture_path, tmp_path):
    """`seq-specs` 至少 7 列 —— 解析器读 `f[6]` 取帧率（源码 :490）。"""
    _types, _rows, seq = _parse(_export(fixture_path, tmp_path, "basic.h264"))
    assert seq is not None, "缺 %;seq-specs 行"
    assert len(seq) >= 7, f"seq-specs 只有 {len(seq)} 列，YUView 读 f[6] 会越界"


def test_column_count_matches_yuview_semantics(fixture_path, tmp_path):
    """**列数决定语义**，故不得出现 9 列（会让 `f[9]` 越界）。"""
    types, rows, _ = _parse(_export(fixture_path, tmp_path, "basic.h264"))
    per_type: dict[int, collections.Counter] = collections.defaultdict(
        collections.Counter
    )
    for f in rows:
        per_type[int(f[5])][len(f)] += 1

    for tid, counts in per_type.items():
        bad = set(counts) - VALID_COLUMN_COUNTS
        assert not bad, (
            f"typeID {tid}（{types.get(tid)}）出现 {bad} 列的行 —— "
            f"YUView 按列数判定标量/向量/线段，9 列会读 f[9] 越界"
        )


def test_first_six_columns_are_integers(fixture_path, tmp_path):
    """前六列全走 `toInt()`（源码 :275-306），非整数会静默变 0。"""
    _types, rows, _ = _parse(_export(fixture_path, tmp_path, "basic.h264"))
    for f in rows[:2000]:  # 抽样，逐行验 30 万行没有额外收益
        for i in range(6):
            int(f[i])  # 抛 ValueError 即失败


def test_declared_types_cover_all_rows(fixture_path, tmp_path):
    """每个数据行的 typeID 必须已声明 —— 否则 YUView 无从着色。"""
    types, rows, _ = _parse(_export(fixture_path, tmp_path, "basic.h264"))
    used = {int(f[5]) for f in rows}
    assert used <= set(types), f"未声明的 typeID: {used - set(types)}"


def test_empty_types_reflect_absent_data(fixture_path, tmp_path):
    """声明了但零行的类型，必须是**数据真的不可得**而非导出漏了。

    `basic.h264` 上 RefIdxL0 与 SliceIdx 都是零行：
    前者因 FFmpeg 的 side data 不含 ref_idx（v0.1 已知限制），
    后者因该流单 slice。多 slice 流上 SliceIdx 必须有行 ——
    否则说明是导出逻辑漏了，不是数据不可得。
    """
    types, rows, _ = _parse(
        _export(fixture_path, tmp_path, "edge_multi_slice.h264")
    )
    per_type = collections.Counter(int(f[5]) for f in rows)
    slice_ids = [t for t, n in types.items() if n == "SliceIdx"]
    assert slice_ids, "未声明 SliceIdx 类型"
    assert per_type[slice_ids[0]] > 0, (
        "多 slice 流上 SliceIdx 仍无数据行 —— 导出逻辑漏了"
    )
