# Feature Specification: v0.6 逐块数据数组式存储

**Feature Branch**: `006-block-array-storage`
**Created**: 2026-08-13
**Status**: Planned
**Depends on**: v0.5（大流内存治理）

## 目标

把 `BlockInfoSet` 的内部存储从「每块一个 pydantic 对象」改为
**numpy 结构化数组**，根治 v0.5 只能绕过的内存碎片问题。

## 依据：原型实测 113 倍差距

同样 20 帧 × 8160 块（1080p 规模），两种存储：

| 方案 | Python 持有 | RSS 增量 | 每块 |
|---|---|---|---|
| A 现状（pydantic 对象） | 404 MB | +652 MB | 2595 B |
| **B 结构化数组** | **4 MB** | **+0 MB** | **23 B** |

**内存降到 1%，且 RSS 零增长** —— 碎片问题随之消失
（碎片源是「每帧上万个小对象交替分配释放」，数组式只有一次分配）。

这个数字大到不需要权衡：v0.5 花了整轮排查、改了两处缓存上限、
还得把判据从 RSS 改成 tracemalloc 持有量，才把 1080p 从 2570MB
降到 891MB；而数组式存储直接把同一份数据从 404MB 降到 4MB。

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
  （现状 404MB；原型实测 4MB，留 5 倍余量给变长字段）
- **SC-602**: `overlay_builder` 与 `export/yuview_csv` **零改动**
  即可工作 —— 验证契约未破
- **SC-603**: 逐块数据逐字段与改造前一致（用现有的 `test_block_fidelity`
  与四个 adapter 的对账测试作回归基准，不新造判据）
- **SC-604**: 叠加层构造耗时不劣化超过 20%
  （视图构造有开销，但省下的分配远大于此 —— 需实测确认）
- **SC-605**: v0.5 的两个内存测试改回 **RSS 判据**并仍通过 ——
  碎片消失后 RSS 重新成为可用指标，这是本 feature 成功的最直接证据

## 非目标

- 不改 `BlockOverlay` 与图元模型（那一层本来就不大）
- 不改逐块**取数**性能。`FfmpegBlockDataProvider._scan` 每次从第 0 帧
  顺序解码，取第 n 帧是 O(n)、累计 O(n²)（v0.4 就如此，非 v0.5 引入）——
  独立问题，另行处理
- 不做磁盘落盘

## 风险

| 风险 | 缓解 |
|---|---|
| 变长字段（MV / extra / GPM）的旁路结构设计复杂 | 先只把定长字段搬进数组，变长字段仍用对象；分两步走，第一步就能拿到大部分收益 |
| `BlockInfo` 视图的构造开销让叠加层变慢 | SC-604 实测把关；必要时给热路径提供数组级批量接口（如 `qp_array()`），绕过逐块视图 |
| 契约破裂波及 export/GUI | SC-602 明确要求那两处零改动 |
