"""VTMBMS Block Statistics 文本格式解析（v0.4 P6）。

格式（VTM 的 `dtrace_blockstatistics.cpp`）：

```
# VTMBMS Block Statistics
# Sequence size: [320x 240]
# Block Statistic Type: PredMode; Integer; [0, 4]
# Block Statistic Type: MVL0; Vector; Scale: 4
# Block Statistic Type: GeoPartitioning; Line;
# Block Statistic Type: GeoMVL0; VectorPolygon; Scale: 4
BlockStat: POC 15 @(   0,   0) [ 4x 4] Depth=4
BlockStat: POC 3 @(   0,   0) [16x16] MVL0={   0,   0}
```

**参照 YUView 的 `StatisticsFileVTMBMS.cpp` 的分支逻辑，不拷贝代码**
（那是 GPLv3，本项目 MIT）—— spec 明确了这条界线。
从该参照提取的两个实现要点：

1. 类型 ID 不在文件里，**按声明顺序分配**
2. 类型关键字用子串匹配，且 `AffineTFVectors` 必须先于 `Vector` 判定
   （否则前者会被误判为后者）

**数据行按 POC 分组**，故可记录每个 POC 的首行偏移以按帧 seek。

## 块的切分依据是「行序」，不是坐标

实测 VTM 源码（`dtrace_blockstatistics.cpp:117`）后修正的一个要点：
色度树的行**写的是亮度坐标**（`cu.Cb().x*2`），故双树帧里
亮度 CU 与色度 CU 会出现**完全相同的 `(x, y, w, h)`**。
按坐标聚合会把两棵树的项混进同一条记录（实测 320x240 单帧 302 处冲突）。

VTM 是「每个 CU 连续写出它的全部统计项」，故正确的切分是**按行序**：
遇到锚点项就开一条新记录。锚点：

* 亮度树 —— 该文件首个数据行的项名（`_CODED` 通道是 `Depth`，
  `_ALL` 通道是 `PredMode`，两条通道的写出顺序不同，故不硬编码）
* 色度树 —— `Depth_Chroma`（两条通道的色度分支都以它开头）

实测两条通道均得 2874 条记录、零孤立行、两棵树零交叉污染。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAGIC = "# VTMBMS Block Statistics"

# 声明行：`# Block Statistic Type: <名>; <类型>; <附加信息>`
_TYPE_RE = re.compile(
    r"^#\s*Block Statistic Type:\s*(?P<name>[^;]+);\s*(?P<type>[^;]+);?\s*(?P<info>.*)$"
)
_SIZE_RE = re.compile(r"^#\s*Sequence size:\s*\[\s*(\d+)x\s*(\d+)\s*\]")
_SCALE_RE = re.compile(r"Scale:\s*(\d+)")
_RANGE_RE = re.compile(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]")

# 数据行：`BlockStat: POC <n> @( x, y) [WxH] <名>=<值>`
# 多边形形式的位置是 `@[(x,y)--(x,y)--...]`，故位置部分分两种
_DATA_RE = re.compile(
    r"^BlockStat:\s*POC\s+(?P<poc>-?\d+)\s+"
    r"(?:@\(\s*(?P<x>-?\d+),\s*(?P<y>-?\d+)\)\s*\[\s*(?P<w>\d+)x\s*(?P<h>\d+)\]"
    r"|@\[(?P<poly>[^\]]*)\])"
    r"\s*(?P<name>[A-Za-z_0-9]+)=(?P<value>.+)$"
)
_POLY_POINT_RE = re.compile(r"\(\s*(-?\d+),\s*(-?\d+)\s*\)")

# 花括号里的值：2 个=Vector、4 个=Line（x0,y0,x1,y1）、
# 6 个=AffineTFVectors（三个控制点）。实测自 VTM 的 dtrace_block_vector /
# dtrace_block_line / dtrace_block_affinetf 的 format 串。
_BRACED_RE = re.compile(r"^\{\s*(-?\d+(?:\s*,\s*-?\d+)*)\s*\}$")
_INT_RE = re.compile(r"-?\d+")

# 类型关键字 → 规范化类型名。**顺序有意义**：AffineTFVectors 与
# VectorPolygon 都含 "Vector"，必须先判长的（YUView 参照的要点 2）
_TYPE_KEYWORDS = (
    ("AffineTFVectors", "affine"),
    ("VectorPolygon", "vector_polygon"),
    ("IntegerPolygon", "integer_polygon"),
    ("FlagPolygon", "flag_polygon"),
    ("Vector", "vector"),
    ("Integer", "integer"),
    ("Flag", "flag"),
    ("Line", "line"),
)


class VtmbmsError(ValueError):
    """VTMBMS 格式错误。带中文说明（章程 VIII）。"""

    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


@dataclass(frozen=True)
class StatType:
    """一个统计项的类型声明。"""

    type_id: int
    """按声明顺序分配 —— 文件里不含该 ID（YUView 参照的要点 1）。"""
    name: str
    kind: str
    """规范化类型：integer / flag / vector / affine / line /
    vector_polygon / integer_polygon / flag_polygon。"""
    scale: int | None = None
    """Vector 类的缩放因子（如 4 表示 1/4 像素精度）。"""
    value_range: tuple[int, int] | None = None
    """Integer 类的取值范围。"""
    raw_info: str = ""


@dataclass
class BlockStat:
    """一条数据行。"""

    poc: int
    name: str
    x: int
    y: int
    width: int
    height: int
    scalar: int | None = None
    vector: tuple[int, int] | None = None
    polygon: tuple[tuple[int, int], ...] = ()
    """多边形角点（GPM 的几何划分用，3–5 个点）。

    注意与 `line` / `affine` 的区别：多边形出现在**位置**部分
    （`@[(x,y)--(x,y)--...]`），而后两者出现在**值**部分。
    """
    line: tuple[int, int, int, int] | None = None
    """GeoPartitioning 的划分线端点 (x0, y0, x1, y1)。P7 的 GPM 图元用。"""
    affine: tuple[tuple[int, int], ...] = ()
    """Affine 的三个控制点 MV。P7 的仿射控制点渲染用。"""


@dataclass
class VtmbmsHeader:
    """文件头。"""

    width: int
    height: int
    types: list[StatType] = field(default_factory=list)

    def by_name(self, name: str) -> StatType | None:
        for t in self.types:
            if t.name == name:
                return t
        return None

    @property
    def type_names(self) -> set[str]:
        return {t.name for t in self.types}


def parse_header(lines) -> VtmbmsHeader:
    """解析头部。头部是文件顶部**连续**的 `#` 行（YUView 参照）。

    :raises VtmbmsError: 缺 magic 行或尺寸行
    """
    width = height = None
    types: list[StatType] = []
    seen_magic = False

    for line in lines:
        line = line.rstrip("\n")
        if not line.startswith("#"):
            break  # 头部结束
        if line.startswith(MAGIC):
            seen_magic = True
            continue

        m = _SIZE_RE.match(line)
        if m:
            width, height = int(m.group(1)), int(m.group(2))
            continue

        m = _TYPE_RE.match(line)
        if m:
            types.append(
                _make_stat_type(
                    len(types), m.group("name").strip(),
                    m.group("type").strip(), m.group("info").strip(),
                )
            )

    if not seen_magic:
        raise VtmbmsError(f"不是 VTMBMS 文件（缺 {MAGIC!r} 行）")
    if width is None or height is None:
        raise VtmbmsError("VTMBMS 头部缺少 Sequence size 行")
    return VtmbmsHeader(width=width, height=height, types=types)


def _make_stat_type(type_id: int, name: str, type_str: str, info: str) -> StatType:
    """按子串匹配判定类型。"""
    kind = "unknown"
    for keyword, normalized in _TYPE_KEYWORDS:
        if keyword in type_str:
            kind = normalized
            break

    scale = None
    m = _SCALE_RE.search(info)
    if m:
        scale = int(m.group(1))

    value_range = None
    m = _RANGE_RE.search(info)
    if m:
        value_range = (int(m.group(1)), int(m.group(2)))

    return StatType(
        type_id=type_id, name=name, kind=kind,
        scale=scale, value_range=value_range, raw_info=info,
    )


def parse_data_line(line: str) -> BlockStat | None:
    """解析一条数据行。非数据行返回 None（不抛 —— 坏行跳过即可）。"""
    m = _DATA_RE.match(line.rstrip("\n"))
    if m is None:
        return None

    name = m.group("name")
    raw = m.group("value").strip()
    poly_src = m.group("poly")

    if poly_src is not None:
        # 多边形形式：位置本身是角点列表
        points = tuple(
            (int(a), int(b)) for a, b in _POLY_POINT_RE.findall(poly_src)
        )
        if not points:
            return None
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        stat = BlockStat(
            poc=int(m.group("poc")), name=name,
            x=min(xs), y=min(ys),
            width=max(xs) - min(xs), height=max(ys) - min(ys),
            polygon=points,
        )
    else:
        stat = BlockStat(
            poc=int(m.group("poc")), name=name,
            x=int(m.group("x")), y=int(m.group("y")),
            width=int(m.group("w")), height=int(m.group("h")),
        )

    bm = _BRACED_RE.match(raw)
    if bm:
        nums = [int(v) for v in _INT_RE.findall(bm.group(1))]
        if len(nums) == 2:
            stat.vector = (nums[0], nums[1])
        elif len(nums) == 4:
            stat.line = (nums[0], nums[1], nums[2], nums[3])
        elif len(nums) == 6:
            stat.affine = ((nums[0], nums[1]), (nums[2], nums[3]), (nums[4], nums[5]))
        # 其它个数：未知形态，保留位置但不猜数值（章程 I.1）
        return stat

    try:
        stat.scalar = int(raw)
    except ValueError:
        # 未知的值形态 —— 保留位置信息但不猜数值（章程 I.1）
        pass
    return stat


def parse_file(path) -> tuple[VtmbmsHeader, dict[int, list[BlockStat]]]:
    """解析整个文件，数据行按 POC 分组（**保持文件内的原始行序**）。

    :returns: (头部, {poc: [数据行]})

    行序必须保留 —— `group_by_block` 靠它切分块（见该函数的说明）。

    坏行跳过而非中断 —— VTM 的统计输出可能因 IBC/Palette 崩溃而截断
    （research §8.1），此时前面完整的帧仍有价值（章程 I.2）。
    **截断的最后一帧不可信**：调用方须用 `complete_pocs` 判断。

    逐行读而非整文件读入 —— UHD 单帧约 25MB，全流可达 GB 级。
    """
    from pathlib import Path

    header: VtmbmsHeader | None = None
    head_lines: list[str] = []
    by_poc: dict[int, list[BlockStat]] = {}

    with Path(path).open(errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if header is None:
                if line.startswith("#"):
                    head_lines.append(line)
                    continue
                header = parse_header(head_lines)
            if not line.startswith("BlockStat"):
                continue
            stat = parse_data_line(line)
            if stat is not None:
                by_poc.setdefault(stat.poc, []).append(stat)

    if header is None:
        header = parse_header(head_lines)  # 只有头部、无数据行
    return header, by_poc


def complete_pocs(by_poc: dict[int, list[BlockStat]]) -> set[int]:
    """哪些 POC 的数据是完整的（**仅当解码器异常退出时才需要**）。

    VTM 遇到 IBC/Palette 会在写出中途抛异常（research §8.1），
    此时最后一个 POC 的数据是截断的 —— 前面的 POC 完整。
    截断帧不得当完整数据用（章程 I.1）。

    「解码器是否正常退出」由调用方判断（`_run_decoder` 的返回码），
    本函数只提供「除最后一个 POC 外都完整」这一保守划分。
    """
    if not by_poc:
        return set()
    pocs = list(by_poc)
    return set(pocs[:-1])


CHROMA_ANCHOR = "Depth_Chroma"
"""色度树记录的起始项。两条通道的色度分支都以它开头（实测 VTM 源码）。"""


@dataclass
class BlockRecord:
    """一个 CU 的全部统计项（把「每项一行」转置成「每块一条」）。"""

    poc: int
    x: int
    y: int
    width: int
    height: int
    is_chroma_tree: bool
    values: dict[str, object] = field(default_factory=dict)
    """项名 → 值。标量为 int，向量为 (x, y)，line/affine 为元组。

    **多边形项不进这里** —— 一个 GPM 的 CU 有两条同名的 `GeoMVL0`
    （两个分区各一条），dict 会让后者覆盖前者。见 `polygons`。
    """
    polygons: list[BlockStat] = field(default_factory=list)
    """多边形形式的数据行（GPM 的分区），按出现顺序。

    单独成列表而非进 `values`：同一个 CU 的两个分区**项名相同**，
    只有顺序能区分（第一条是分区 0）。实测 GPM 的 CU 恒有两条。
    """

    @property
    def degenerate(self) -> bool:
        """锚点行的尺寸为 0 —— 见 group_by_block 的说明。"""
        return self.width <= 0 or self.height <= 0


def group_by_block(stats: list[BlockStat]) -> list[BlockRecord]:
    """把「每块每项一行」转置成「每块一条记录」。

    **按行序切分而非按坐标**：色度树的行写的是亮度坐标
    （`cu.Cb().x*2`），双树帧里两棵树会出现完全相同的 (x, y, w, h) ——
    按坐标聚合会把两棵树混成一条（模块 docstring 有实测数据）。

    锚点识别：`Depth_Chroma` 开启色度记录；**首个数据行的项名**
    开启亮度记录（`_CODED` 通道是 `Depth`，`_ALL` 是 `PredMode`，
    不硬编码通道差异）。

    退化块（锚点尺寸 `[ 0x 0]`）**不丢弃而是修正**：那是局部双树里
    亮度区域无效的色度 CU（`cu.lwidth()` 返回 0），其后续色度项行带着
    真实的位置与尺寸。实测 18/18 个这类记录都能唯一恢复。
    早先的实现直接丢弃它们 —— 那会丢掉真实存在的编码块（章程 I.1）。
    """
    if not stats:
        return []

    luma_anchor = next(
        (s.name for s in stats if s.name != CHROMA_ANCHOR), None
    )
    out: list[BlockRecord] = []
    cur: BlockRecord | None = None

    for s in stats:
        if s.name == CHROMA_ANCHOR or s.name == luma_anchor:
            cur = BlockRecord(
                poc=s.poc, x=s.x, y=s.y, width=s.width, height=s.height,
                is_chroma_tree=(s.name == CHROMA_ANCHOR),
            )
            out.append(cur)
        elif cur is None:
            continue  # 锚点前的孤立行（实测不出现，防御性跳过）

        # 多边形行单独收 —— 同一 CU 的两个 GPM 分区项名相同，
        # 进 values 会互相覆盖。它们的「位置」是角点列表而非 CU 几何，
        # 故也不参与下面的退化位置修正。
        if s.polygon:
            cur.polygons.append(s)
            continue

        value: object | None = None
        if s.vector is not None:
            value = s.vector
        elif s.line is not None:
            value = s.line
        elif s.affine:
            value = s.affine
        elif s.scalar is not None:
            value = s.scalar
        if value is not None:
            cur.values[s.name] = value

        # 退化锚点的位置修正：用后续行里首个有效几何
        if cur.degenerate and s.width > 0 and s.height > 0:
            cur.x, cur.y, cur.width, cur.height = s.x, s.y, s.width, s.height

    return out
