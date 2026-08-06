"""YUView Statistics CSV 导出（T109、FR-038、SC-008）。

格式见 ``contracts/yuview-stats-csv.md``。

**契约级约束：同一 (POC, typeID) 的数据行必须连续。**
YUView 的解析器按 (POC, type) 记录文件偏移，行序打乱会导致部分数据不显示。
故写出顺序严格为 POC 外层、typeID 内层。

配色取自 ``models/palette`` —— 与 GUI 叠加层同源，
这样同一份数据在本工具与 YUView 里颜色一致，用户可交叉验证。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Iterator, TextIO

from video_analyzer.models import palette
from video_analyzer.models.blocks import BlockInfoSet
from video_analyzer.models.enums import QpGranularity

SYNTAX_VERSION = "v1.22"

# typeID 分配（与 contracts/yuview-stats-csv.md 的表格一致）
TYPE_MB_TYPE = 0
TYPE_QP = 1
TYPE_MV_L0 = 2
TYPE_MV_L1 = 3
TYPE_REF_IDX_L0 = 4
TYPE_SLICE_IDX = 5
TYPE_MB_PARTITION = 6


def write_header(
    out: TextIO,
    *,
    basename: str,
    width: int,
    height: int,
    frame_rate: float | None,
) -> None:
    """写头部：序列信息 + 类型声明。"""
    out.write(f"%;syntax-version;{SYNTAX_VERSION}\n")
    # frame_rate 不可得时写 0 —— 这是 YUView 格式的限制而非伪造数据；
    # 真实的时间戳可用性在 JSON 导出的 timestamps.availability 中如实记录。
    fps = f"{frame_rate:g}" if frame_rate else "0"
    out.write(f"%;seq-specs;{basename};0;{width};{height};{fps}\n")

    # type 0: 宏块类型（map）
    out.write(f"%;type;{TYPE_MB_TYPE};MBType;map\n")
    for mb in palette.MB_TYPE_ORDER:
        r, g, b, a = palette.mb_type_color(mb)
        out.write(f"%;mapColor;{palette.mb_type_map_value(mb)};{r};{g};{b};{a}\n")

    # type 1: QP（range）
    out.write(f"%;type;{TYPE_QP};QP;range\n")
    out.write(f"%;defaultRange;{palette.QP_MIN};{palette.QP_MAX};heat\n")

    # type 2/3: 运动矢量（vector）
    for type_id, name, color in (
        (TYPE_MV_L0, "MVL0", palette.MV_L0_COLOR),
        (TYPE_MV_L1, "MVL1", palette.MV_L1_COLOR),
    ):
        out.write(f"%;type;{type_id};{name};vector\n")
        out.write(f"%;vectorColor;{color[0]};{color[1]};{color[2]};{color[3]}\n")
        out.write(f"%;scaleFactor;{palette.MV_SCALE_FACTOR}\n")

    # type 4: 参考索引（range）
    out.write(f"%;type;{TYPE_REF_IDX_L0};RefIdxL0;range\n")
    out.write("%;defaultRange;0;15;cool\n")

    # type 5: 切片索引（map）
    out.write(f"%;type;{TYPE_SLICE_IDX};SliceIdx;map\n")
    for i, (r, g, b, a) in enumerate(palette.SLICE_BOUNDARY_COLORS):
        out.write(f"%;mapColor;{i};{r};{g};{b};{a}\n")

    # type 6: 分区方式（map）
    out.write(f"%;type;{TYPE_MB_PARTITION};MBPartition;map\n")
    for i in sorted(palette.PARTITION_COLORS):
        r, g, b, a = palette.PARTITION_COLORS[i]
        out.write(f"%;mapColor;{i};{r};{g};{b};{a}\n")


def _rows_for_type(blocks: BlockInfoSet, poc: int, type_id: int) -> Iterator[str]:
    """产出某个 (POC, typeID) 的全部数据行。

    数据不可得的项**不产出行** —— 留空比涂错好（章程 I.1）。
    """
    if type_id == TYPE_MB_TYPE:
        for b in blocks.blocks:
            v = palette.mb_type_map_value(b.mb_type)
            yield f"{poc};{b.x};{b.y};{b.width};{b.height};{type_id};{v}\n"

    elif type_id == TYPE_QP:
        for b in blocks.blocks:
            # 只有块级 QP 才导出 —— slice 级 QP 冒充块级会误导用户
            if b.qp is None or b.qp_granularity is not QpGranularity.BLOCK:
                continue
            yield f"{poc};{b.x};{b.y};{b.width};{b.height};{type_id};{b.qp}\n"

    elif type_id in (TYPE_MV_L0, TYPE_MV_L1):
        want = 0 if type_id == TYPE_MV_L0 else 1
        for b in blocks.blocks:
            for mv in b.motion_vectors:
                if mv.list_idx != want:
                    continue
                # 写原始 1/4 像素整数 —— YUView 按 scaleFactor 换算
                yield (
                    f"{poc};{mv.part_x};{mv.part_y};{mv.part_w};{mv.part_h};"
                    f"{type_id};{mv.mv_x};{mv.mv_y}\n"
                )

    elif type_id == TYPE_REF_IDX_L0:
        for b in blocks.blocks:
            for mv in b.motion_vectors:
                if mv.list_idx != 0 or mv.ref_idx is None:
                    continue
                yield (
                    f"{poc};{mv.part_x};{mv.part_y};{mv.part_w};{mv.part_h};"
                    f"{type_id};{mv.ref_idx}\n"
                )

    elif type_id == TYPE_SLICE_IDX:
        for b in blocks.blocks:
            if b.slice_index is None:
                continue
            v = b.slice_index % len(palette.SLICE_BOUNDARY_COLORS)
            yield f"{poc};{b.x};{b.y};{b.width};{b.height};{type_id};{v}\n"

    elif type_id == TYPE_MB_PARTITION:
        from video_analyzer.core.overlay_builder import _partition_class

        for b in blocks.blocks:
            v = _partition_class(b)
            yield f"{poc};{b.x};{b.y};{b.width};{b.height};{type_id};{v}\n"


ALL_TYPES = (
    TYPE_MB_TYPE,
    TYPE_QP,
    TYPE_MV_L0,
    TYPE_MV_L1,
    TYPE_REF_IDX_L0,
    TYPE_SLICE_IDX,
    TYPE_MB_PARTITION,
)


def write_csv(
    session,
    out_path: Path,
    *,
    frames: list[int] | None = None,
    progress=None,
) -> Path:
    """导出逐块统计 CSV。

    :param frames: 要导出的帧（解码序）；None 表示全部
    :param progress: 可选回调 ``(done, total)``
    """
    index = session.require_index()
    entries = index.entries
    targets = frames if frames is not None else [e.decode_order for e in entries]

    first = entries[0] if entries else None
    width, height = (0, 0)
    if first is not None:
        width, height = session._dimensions(first)
    basename = out_path.stem.removesuffix("_stats")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out_path.parent, suffix=".csv.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            write_header(
                f,
                basename=basename,
                width=width or 0,
                height=height or 0,
                frame_rate=(
                    float(session.track.frame_rate)
                    if session.track.frame_rate
                    else None
                ),
            )
            total = len(targets)
            for n, decode_order in enumerate(targets):
                entry = index.entry(decode_order)
                if entry is None:
                    continue
                blocks = session.blocks(decode_order)
                if not blocks.ok:
                    continue
                # POC 列用显示序号 —— YUView 按它与 YUV 帧对齐；
                # 真实 PicOrderCnt 在 JSON 导出中如实记录
                poc = (
                    entry.display_order
                    if entry.display_order is not None
                    else entry.decode_order
                )
                # **行序约束**：POC 外层、typeID 内层，保证
                # 同一 (POC, type) 的行连续（见模块 docstring）
                for type_id in ALL_TYPES:
                    for line in _rows_for_type(blocks, poc, type_id):
                        f.write(line)
                if progress is not None:
                    progress(n + 1, total)
        os.replace(tmp, out_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return out_path
