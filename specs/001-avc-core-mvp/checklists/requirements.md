# Checklist: 需求质量检查 (001-avc-core-mvp)

**用途**: spec 的"单元测试"。每项检查 spec 本身的质量，而非实现。
**最后检查**: 2026-07-31

---

## 完整性

- [x] 每个用户故事都有优先级与独立测试判据
- [x] 每个用户故事的验收场景为 Given/When/Then 形式
- [x] 边界场景已单独列出（11 项）
- [x] 每个 FR 可追溯到至少一个用户故事或章程条款
- [x] 每个 SC 可测量且有具体阈值
- [x] Assumptions 明确记录了范围限定与被排除项

## 无歧义

- [x] 无 `[NEEDS CLARIFICATION]` 遗留项
- [x] 性能指标有具体数字（5s/15s/0.5s/2s/2GB/200ms）而非"快"/"流畅"
- [x] "编码工具"已展开为具体清单（FR-014 列出 13 类）而非泛指
- [x] 支持的输入格式已枚举（FR-001）
- [x] 明确区分了 MUST 与范围外项

## 可测试性

- [x] 每条 SC 在 quickstart.md §5 有对应的可执行验证步骤
- [x] SC-004 有客观比对基准（`trace_headers` 输出）而非人工判断
- [x] SC-005 有具体对照码流组（6 组）
- [x] 坏流场景有明确的构造方式（quickstart §2）
- [x] 测试素材可脚本复现，不依赖外网（章程 VII.2）

## 章程遵从

- [x] I 真实性：FR-017/FR-031 强制来源标注与不可用显式化；data-model 有 `AvailabilityState`
- [x] II 分层：FR-025 要求解码失败不影响语法层；US2 验收场景 4 覆盖坏流
- [x] III 解耦：FR-004 要求 ES 可导出；`ElementaryStream` 为统一契约
- [x] IV adapter：FR-044 要求外部工具缺失时启动成功；SC-011 验证
- [x] V 薄 GUI：FR-040 要求 CLI 等价能力；cli-contract.md 定义完整
- [x] VI 大流：FR-041/043 要求增量索引与缓存上限；SC-002/009 验证
- [x] VII 测试：contracts/ 下 3 个 schema + 2 个格式约定文档
- [x] VIII 中文：FR-045；spec 全文中文

## 范围边界

- [x] 明确排除项已记录：MBAFF/PAFF 逐块叠加、4:4:4、12-bit、SVC/MVC、
      实时播放、质量指标、两流对比、TS 合规校验
- [x] 每个排除项有理由（而非仅列出）
- [x] 跨版本内容已移入 [`ROADMAP.md`](../../ROADMAP.md)
- [x] v0.1 只做 H.264 的理由有实测数据支撑（research.md §3.4）

## 待确认项（不阻塞实现，实现期验证）

- [ ] `venc_params` side data 的逐块 QP 字节布局 — P8 前做 spike
      （已确认 side data 存在；若布局不可用则降级为 slice QP 并标注 `qp_granularity`）
- [ ] YUView 对 `framerate=0` 的 `seq-specs` 容忍度 — 导出器实现时用真实 YUView 验证
- [ ] `pyqtgraph` 在万帧数据上的交互性能 — P9 时评估，备选方案为降采样绘制

上述三项均已在 plan.md 风险表或 contracts 中记录降级方案，不构成需求歧义。
