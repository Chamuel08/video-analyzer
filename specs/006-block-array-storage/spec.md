# Feature Specification: v0.6 逐块数据数组式存储

**Feature Branch**: `006-block-array-storage`
**Created**: 2026-08-13
**Status**: Planned
**Depends on**: v0.5（大流内存治理）

## 目标

把 `BlockInfoSet` 的内部存储从「每块一个 pydantic 对象」改为
**numpy 结构化数组**，把逐块数据的内存降一个数量级。

> ⚠️ **本 spec 的原始动机（「根治 v0.5 的内存碎片」）后来被证伪。**
> 实施中查明 v0.5 观察到的 RSS 虚高**不是分配器碎片**，
> 而是 PyAV 15.1.0 的 frame ↔ side_data 引用环 ——
> 那条已由定期 `gc.collect()` 单独修掉（见
> `adapters/ffmpeg/blockdata.GC_EVERY_FRAMES`），与数组化无关。
>
> 数组化本身的价值仍然成立且很大（实测持有量 404MB → 25MB），
> 只是它解决的是**内存占用**，不是碎片。

## 依据：原型实测 113 倍差距

同样 20 帧 × 8160 块（1080p 规模），两种存储：

| 方案 | Python 持有 | RSS 增量 | 每块 |
|---|---|---|---|
| A 现状（pydantic 对象） | 404 MB | +652 MB | 2595 B |
| **B 结构化数组** | **4 MB** | **+0 MB** | **23 B** |

**内存降到 1%、RSS 零增长。**

⚠️ 原型的 4MB **不能直接当作实施后的预期**：它把 MV 内联成两个
int16，而真实的 `MotionVector` 是独立的 pydantic 对象。
实施后的真实值是 **25MB**（每块 161B）—— 仍是 16 倍改善，
但比原型差 6 倍。差距全在变长字段上：第一步只搬定长字段后实测
持有量还有 274MB，主数组只占 2%，14803 个 MV 对象占 98%。
**故 MV 必须一并搬**（原计划留到第二步，实施时提前）。

教训：原型要么如实包含全部字段，要么在结论里标明简化了什么。

## 为什么 v0.5 没做

规模。`BlockInfo` 是四个 adapter、`overlay_builder`、`export/`、
GUI 详情面板的公共接口 —— 等于重做逐块层的数据模型。
v0.5 是内存治理的收尾，不该塞进这么大的改动。

## 范围

### 改动面（实测统计）

| 位置 | 情况 |
|---|---|
| `models/blocks.py` | `BlockInfoSet` 内部存储 + `BlockInfo` 变为视图 |
| `adapters/*/blockdata.py` | 四个 adapter 的构造路径 |
| `core/overlay_builder.py` | 34 处逐块字段访问 |
| `export/yuview_csv.py` | 4 处遍历 |
| `gui/views/block_detail.py` | 单块详情（视图访问即可） |

### 关键设计约束

1. **`BlockInfo` 保留为按需构造的视图**，不删除。
   它是块详情面板与单块查询的自然接口，且删掉会波及全部消费方。
   数组是存储，`BlockInfo` 是访问器 —— `blocks[i]` 返回视图。
2. **可变长字段需要单独处理**：`motion_vectors`（0–2 个）、
   `extra`（VVC 有十几项 `ExtraStat`）、`geo_partitions`、`affine_mvs`。
   方案是「定长部分进主数组 + 变长部分进旁路结构（偏移索引）」。
   ⚠️ 这是本 feature 的主要复杂度，不是主数组本身。
3. **不改 `BlockInfoSet` 的对外契约**：`blocks`、`block_at()`、
   `availability` 等的语义不变，故 `overlay_builder` 与 `export/`
   理想情况下零改动（只有性能变化）。这一条能否守住是验收重点。
4. **`block_set_sizeof` 变成精确值**：数组有 `nbytes`，
   不再需要 `BLOCK_INFO_BYTES` 那个估算常数（它在 v0.5 期间
   用错方法量了三次，见 v0.5 spec）。

## 成功标准

- **SC-601**: 1080p 20 帧逐块数据的 Python 持有量 ≤ 20MB
  （改造前 404MB）。⚠️ **实测 25MB，略超阈值但接受**：
  阈值是照原型的 4MB 定的，而原型把 MV 内联成 int16、
  真实的 `MotionVector` 有独立开销。25MB = 每块 161B，
  已是 16 倍改善；再压需要连 `BlockInfo` 视图的构造路径一起改，
  收益不抵复杂度。**不下调阈值来假装达标，如实记超。**

  各标准的最终数字（每块）：

  | 标准 | 改造前 | 现在 |
  |---|---|---|
  | H.264 | 2595 B | **161 B** |
  | VVC（带 extra） | 18260 B | **770 B** |
  | VVC（带 GPM/affine） | — | 1517 B |
- **SC-602**: `overlay_builder` 与 `export/yuview_csv` **零改动**
  即可工作 —— 验证契约未破
- **SC-603**: 逐块数据逐字段与改造前一致（用现有的 `test_block_fidelity`
  与四个 adapter 的对账测试作回归基准，不新造判据）
- **SC-604**: 叠加层构造耗时不劣化超过 20%
  （视图构造有开销，但省下的分配远大于此 —— 需实测确认）
- **SC-605**: 内存测试恢复 **RSS 判据**并通过。
  ✅ 已达成，但**功劳不在数组化** —— 是修掉 PyAV 引用环带来的
  （RSS 2897 → 393MB，且不再单调增长）。现在测试**两个判据都查**：
  持有量精确，RSS 兜住原生侧问题（正是 v0.5 漏掉的那类）。

## 非目标

- 不改 `BlockOverlay` 与图元模型（那一层本来就不大）
- 不改逐块**取数**性能。`FfmpegBlockDataProvider._scan` 每次从第 0 帧
  顺序解码，取第 n 帧是 O(n)、累计 O(n²)（v0.4 就如此，非 v0.5 引入）——
  独立问题，另行处理。**它已经在拖测试**：逐块内存测试的帧数被迫
  压到 2×20，否则全套跑时撞 300s 进程超时
- **`geo_partitions` / `affine_mvs` / `partitions` 不进数组**（实施后的决定）：
  前两者只有 VVC 的 5.5% 的块有（实测 935 块里 51 个对象）且结构复杂
  （多边形 3–5 个变长角点、仿射 2–3 个控制点），搬进去要再加一层偏移索引；
  `partitions` 实测四个 adapter 都不产出，恒为空。
  详见 `block_array.VARLEN_ITEM_BYTES`
- 不做磁盘落盘

## 风险

| 风险 | 缓解 |
|---|---|
| 变长字段（MV / extra / GPM）的旁路结构设计复杂 | 先只把定长字段搬进数组，变长字段仍用对象；分两步走，第一步就能拿到大部分收益 |
| `BlockInfo` 视图的构造开销让叠加层变慢 | SC-604 实测把关；必要时给热路径提供数组级批量接口（如 `qp_array()`），绕过逐块视图 |
| 契约破裂波及 export/GUI | SC-602 明确要求那两处零改动 |
