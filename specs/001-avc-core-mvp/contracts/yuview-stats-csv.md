# Contract: YUView Statistics CSV 导出格式

**对应需求**: FR-038、SC-008
**目的**: 导出逐块统计为 YUView 兼容格式，使用户可用 YUView 独立加载并交叉验证本工具的
逐块数据（章程 I 的可验证性、章程 III 的第三方验证要求）。

格式定义来源见 [research.md §2](../research.md)。本文约定 v0.1 的**具体导出内容**。

---

## 文件命名

```
<basename>_stats.csv          # 逐块统计
<basename>.yuv                # 配套裸数据（可选，--with-yuv 时导出）
```

YUView 要求 CSV 与其描述的序列在 `seq-specs` 中基名一致。

---

## 头部

```
%;syntax-version;v1.22
%;seq-specs;<basename>;0;<width>;<height>;<framerate>
```

`framerate` 不可得时写 `0`（YUView 容忍此值；这是格式限制而非违反章程 I —
真实的时间戳可用性在 JSON 导出的 `timestamps.availability` 中如实记录）。

---

## v0.1 导出的统计类型

| typeID | name | kind | 说明 | 来源 FR |
|---|---|---|---|---|
| 0 | `MBType` | map | 宏块类型分类着色 | FR-027 |
| 1 | `QP` | range | 宏块 QP 热力图 | FR-027 |
| 2 | `MVL0` | vector | List0（前向）运动矢量 | FR-027 |
| 3 | `MVL1` | vector | List1（后向）运动矢量 | FR-027 |
| 4 | `RefIdxL0` | range | List0 参考索引 | FR-026 |
| 5 | `SliceIdx` | map | slice 归属（用于 slice 边界可视化） | FR-027 |
| 6 | `MBPartition` | map | 分区方式 | FR-027 |

### type 0: MBType (map)

```
%;type;0;MBType;map
%;mapColor;0;0;0;255;160      # intra_4x4    蓝
%;mapColor;1;0;80;255;160     # intra_8x8
%;mapColor;2;0;160;255;160    # intra_16x16
%;mapColor;3;255;0;255;160    # intra_pcm    洋红
%;mapColor;4;255;0;0;160      # inter_16x16  红
%;mapColor;5;255;80;0;160     # inter_16x8
%;mapColor;6;255;160;0;160    # inter_8x16
%;mapColor;7;255;200;0;160    # inter_8x8
%;mapColor;8;255;255;0;160    # inter_sub8x8 黄
%;mapColor;9;0;255;0;160      # skip         绿
%;mapColor;10;0;255;160;160   # direct
%;mapColor;11;128;128;128;160 # unknown      灰
```

映射值与 `models/enums.py:MbType` 的序号一一对应。**GUI 叠加层必须使用同一配色**
（单一配色定义源 `gui/i18n/labels.py:MB_TYPE_COLORS`），保证工具内叠加与 YUView 显示一致。

### type 1: QP (range)

```
%;type;1;QP;range
%;defaultRange;0;51;heat
```

H.264 QP 取值范围 0–51。`unavailable` 或仅 slice 级可得时**不写该 type 的数据行**
（章程 I.1：不得把 slice QP 伪装成块级）。

### type 2/3: MVL0 / MVL1 (vector)

```
%;type;2;MVL0;vector
%;vectorColor;255;0;0;255
%;scaleFactor;4
%;type;3;MVL1;vector
%;vectorColor;0;0;255;255
%;scaleFactor;4
```

`scaleFactor = 4` 对应 H.264 的 1/4 像素精度：数据行写**原始 1/4 像素单位整数**，
YUView 除以 4 得像素位移。前向红、后向蓝，与 GUI 叠加层一致。

### type 4: RefIdxL0 (range)

```
%;type;4;RefIdxL0;range
%;defaultRange;0;15;cool
```

### type 5: SliceIdx (map)

```
%;type;5;SliceIdx;map
%;mapColor;0;255;255;255;80
%;mapColor;1;255;255;0;80
%;mapColor;2;0;255;255;80
%;mapColor;3;255;0;255;80
```

slice 数超过 4 时按 `idx % 4` 循环取色。

### type 6: MBPartition (map)

```
%;type;6;MBPartition;map
%;mapColor;0;255;255;255;100   # 16x16
%;mapColor;1;255;220;180;100   # 16x8
%;mapColor;2;255;180;220;100   # 8x16
%;mapColor;3;180;255;220;100   # 8x8
%;mapColor;4;220;180;255;100   # 8x8 以下
```

---

## 数据行

固定 8 列，第 8 列仅 vector 类型填写：

```
POC;x;y;width;height;typeID;value_or_vecX;vecY
```

标量示例（宏块 (64,32)，QP=26）：

```
0;64;32;16;16;1;26
```

矢量示例（同宏块，MVL0 原始值 (12,-8) → 像素 (3.0,-2.0)）：

```
0;64;32;16;16;2;12;-8
```

矢量按**分区**而非宏块写出：一个 16x8 分区的 MV 行 `w;h` 为 `16;8`，
坐标为分区左上角。

---

## 强制约束：行序

YUView 解析器按 `(POC, typeID)` 记录文件偏移，**同一 POC 与 typeID 的所有行必须连续**，
否则部分数据不显示（见 research.md §2）。

导出器必须按此顺序写出：

```
for poc in sorted(pocs):
    for type_id in sorted(type_ids):
        for row in rows_of(poc, type_id):
            write(row)
```

**这是一条契约级要求，必须有测试断言**（`tests/contract/test_yuview_csv_ordering.py`）：
读回导出的 CSV，验证任意 `(POC, typeID)` 组合的行号集合是连续区间。

---

## POC 取值

`POC` 列使用 `FrameIndexEntry.display_order`（显示顺序序号）而非 H.264 的 `PicOrderCnt`。
理由：YUView 用该列与 YUV 文件的帧序号对齐，必须是从 0 开始的连续显示序号。
真实的 `PicOrderCnt` 在 JSON 导出中如实记录。

---

## 不导出的内容

- 帧内预测方向：H.264 的 4x4 子块级方向需 slice data 解析，v0.1 不做（见 spec Assumptions）
- 变换系数与残差：v0.1 范围外
- 环路滤波边界强度：v0.1 范围外（见 research.md §1 的 VQ Analyzer 对比）
