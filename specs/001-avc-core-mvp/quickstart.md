# Quickstart: v0.1 核心框架 + H.264/AVC 分析

**用途**: 开发环境搭建、测试素材生成、以及**验收场景手册**——
每个 Success Criteria 对应一组可执行的验证步骤。

---

## 1. 环境准备

前置条件：Python 3.11+、FFmpeg 8.x 在 PATH 中。

```bash
cd /Users/wendong_zhangwendong/codec/video_analyzer
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
va doctor          # 确认外部工具与能力可用性
```

`va doctor` 应显示 ffmpeg/ffprobe 版本与五项能力全部可用。
若 ffmpeg 缺失，语法层仍应显示可用（SC-011）。

---

## 2. 生成测试素材

所有测试码流由脚本生成，不依赖外网（章程 VII.2）：

```bash
python scripts/gen_fixtures.py --out tests/fixtures/
```

产出清单：

### 基础流（US1 容器覆盖）

| 文件 | 用途 |
|---|---|
| `basic.h264` | 裸 Annex-B，1080p/60 帧/GOP 15 |
| `basic.mp4` | 同内容封装为 MP4（AVCC extradata） |
| `basic.ts` | 同内容封装为 MPEG-2 TS |
| `basic.mkv` | 同内容封装为 Matroska |
| `multi_stream.ts` | 含两路视频 + 一路音频（FR-002 轨道选择） |

### 工具对照流（SC-005，每组仅一个开关不同）

| 文件对 | 差异开关 |
|---|---|
| `tool_cabac.h264` / `tool_cavlc.h264` | `entropy_coding_mode_flag` |
| `tool_8x8dct_on.h264` / `tool_8x8dct_off.h264` | `transform_8x8_mode_flag` |
| `tool_wpred_on.h264` / `tool_wpred_off.h264` | `weighted_pred_flag` |
| `tool_deblock_on.h264` / `tool_deblock_off.h264` | `disable_deblocking_filter_idc` |
| `tool_ref1.h264` / `tool_ref4.h264` | `max_num_ref_frames` |
| `tool_direct_spatial.h264` / `tool_direct_temporal.h264` | `direct_spatial_mv_pred_flag` |

### 边界与坏流（SC-006、Edge Cases）

| 文件 | 构造方式 |
|---|---|
| `corrupt_truncated.h264` | 截断至 60% 字节 |
| `corrupt_bitflip.h264` | 随机翻转若干比特（固定 seed 保证可复现） |
| `corrupt_no_sps.h264` | 移除首个 SPS NAL |
| `corrupt_no_idr.h264` | 从第二个 GOP 中间起截取（无 IDR 开头） |
| `edge_multi_sps.h264` | 两个 SPS 共用 id=0（id 复用场景） |
| `edge_multi_slice.h264` | 每帧 4 个 slice |
| `edge_single_frame.h264` | 仅 1 帧 |
| `edge_10bit.h264` | High 10 profile |
| `edge_422.h264` | High 4:2:2 profile |
| `edge_res_change.h264` | 中途分辨率变化（两段拼接） |

### 大流（SC-002、SC-009；`--large` 时生成，默认跳过）

| 文件 | 规格 |
|---|---|
| `large_1080p.h264` | 1920x1080 / 3000 帧 |
| `large_uhd.h264` | 3840x2160 / 3000 帧 |

---

## 3. 运行测试

```bash
pytest                              # 全部
pytest tests/unit                   # 单元
pytest tests/contract               # schema 契约
pytest tests/integration            # 集成（需 ffmpeg）
pytest tests/gui                    # GUI 冒烟（需显示环境）
pytest -m large                     # 大流性能测试（需先 gen_fixtures --large）
```

---

## 4. 启动 GUI

```bash
python analyze.py                        # 空窗口，从菜单打开文件
python analyze.py tests/fixtures/basic.mp4   # 直接打开
```

预期界面布局（对标 StreamEye 的多面板停靠）：

```
┌─────────────────────────────────────────────────────────────┐
│ 文件  视图  叠加层  导出  帮助                                │
├──────────┬────────────────────────────────┬─────────────────┤
│ 缩略图    │                                │ 语法树           │
│ ┌──┐     │      解码图 + 叠加层            │ ▸ AU 0          │
│ │I │     │      (QGraphicsView)           │   ▸ SPS         │
│ ├──┤     │                                │     profile_idc │
│ │B │     │      缩放/平移                  │   ▸ PPS         │
│ ├──┤     │                                │   ▸ Slice(IDR)  │
│ │P │     │                                │ ▸ AU 1          │
│ └──┘     │                                ├─────────────────┤
│          │                                │ 编码工具         │
│          │                                │ 熵编码   CABAC   │
├──────────┴────────────────────────────────┴─────────────────┤
│ 帧大小柱状图 / QP 曲线  (pyqtgraph)                          │
├─────────────────────────────────────────────────────────────┤
│ 帧 12/250  POC 24  类型 B  大小 3.2KB  QP 28  │  问题: 0     │
└─────────────────────────────────────────────────────────────┘
```

---

## 5. 验收场景手册

按 Success Criteria 逐条验证。每条给出可执行命令与判定标准。

### SC-001 四种输入的 ES 抽取

```bash
for f in basic.h264 basic.mp4 basic.ts basic.mkv; do
  va extract tests/fixtures/$f --out /tmp/es_$f.h264
  ffprobe -v error -count_frames -select_streams v \
    -show_entries stream=nb_read_frames -of csv=p=0 /tmp/es_$f.h264
done
```

**通过标准**：四条命令均成功，四个输出的帧数均为 60 且彼此一致。

### SC-002 首帧可见时间

```bash
python scripts/gen_fixtures.py --large --out tests/fixtures/
pytest tests/integration/test_performance.py -m large -k first_frame -v
```

**通过标准**：1080p/3000 帧 ≤ 5s；UHD/3000 帧 ≤ 15s。

### SC-003 帧跳转延迟

```bash
pytest tests/integration/test_performance.py -k seek -v
```

**通过标准**：同 GOP 内 ≤ 0.5s，跨 GOP ≤ 2s。

### SC-004 语法解析与 trace_headers 一致性

这是最关键的正确性门禁（章程 I）。

```bash
pytest tests/integration/test_trace_headers_parity.py -v
```

测试做法：对每条 fixture，分别取

```bash
ffmpeg -loglevel trace -i <in> -c copy -bsf:v trace_headers -f null - 2>&1
```

的解析结果与本工具 `va frames --json` / 内部语法树逐元素比对
（元素名、值、比特偏移三项全比）。

**通过标准**：差异数为 0。任何差异都是缺陷，不接受"已知差异"白名单。

### SC-005 工具识别区分度

```bash
pytest tests/integration/test_tool_discrimination.py -v
```

对 6 组对照流，断言目标工具项的 `state`/`value_display` 不同，
且其余工具项相同（避免误把无关差异当作区分）。

```bash
# 手工验证示例
va tools tests/fixtures/tool_cabac.h264 --json | jq '.tools[]|select(.tool_id=="entropy_coding")'
va tools tests/fixtures/tool_cavlc.h264 --json | jq '.tools[]|select(.tool_id=="entropy_coding")'
```

**通过标准**：前者 `value_display` 为 `CABAC`，后者为 `CAVLC`，
且各自 `evidence[0].element_value` 分别为 1 与 0。

### SC-006 坏流鲁棒性

```bash
pytest tests/integration/test_corrupt_streams.py -v
```

对 4 个坏流分别执行 `va analyze`：

**通过标准**：进程不崩溃（无 traceback 泄漏到 stderr），
退出码为 0 或 4（非 crash），产出的 JSON 中 `issues` 数组非空，
且每个 issue 含 `nal_index` 与 `bit_offset` 或 `byte_offset`。

### SC-007 逐块数据一致性

```bash
pytest tests/integration/test_block_fidelity.py -v
```

对 100 个抽样宏块，比对 `va blocks --json` 输出与 FFmpeg side data 原始值。

**通过标准**：MV 分量、QP、参考索引差异数为 0。

### SC-008 导出格式合规

```bash
va analyze tests/fixtures/basic.mp4 --out /tmp/report
pytest tests/contract -v
```

JSON 校验自动化；CSV 需人工确认一次：

```bash
# 若本机装有 YUView
open -a YUView /tmp/report/basic_stats.csv
```

**通过标准**：JSON 通过 schema 校验；CSV 在 YUView 中可加载并显示 MBType/QP/MV 叠加。

### SC-009 内存有界

```bash
pytest tests/integration/test_performance.py -k memory -m large -v
```

**通过标准**：连续浏览 500 帧后 RSS ≤ 2GB，且后 250 帧的 RSS 增长 < 前 250 帧增长的 50%
（证明缓存淘汰生效而非单调增长）。

### SC-010 UI 响应性

```bash
pytest tests/gui/test_responsiveness.py -v
```

**通过标准**：索引进行中，模拟点击事件的处理延迟 ≤ 200ms；取消按钮生效时间 ≤ 500ms。

### SC-011 外部工具缺失降级

```bash
env PATH=/usr/bin:/bin va doctor          # 隔离出 ffmpeg
env PATH=/usr/bin:/bin va tools tests/fixtures/basic.h264
```

**通过标准**：`va doctor` 正常输出并标注像素/逐块能力不可用；
`va tools` 对裸流**仍成功输出完整工具清单**（语法层无外部依赖）；
GUI 能启动并在状态栏提示受影响能力。

---

## 6. 常见问题

**GUI 启动报 Qt 平台插件错误**：确认 PySide6 完整安装
（`pip install --force-reinstall PySide6`），macOS 上无需额外安装 Qt。

**`va analyze` 在 UHD 流上很慢**：逐块提取是瓶颈，
用 `--no-blocks` 或 `--frames 0-99` 限定范围。

**trace_headers 比对测试失败**：这是真缺陷，不要跳过。
先用 `pytest -k <fixture名> -v --tb=long` 定位到具体语法元素，
再检查 `syntax/h264/` 中对应的解析逻辑。
