# 数据库慢查询巡检与优化平台

> 一个给自己用的 PostgreSQL 巡检工具：自动发现慢查询 → 诊断原因 → 生成优化方案 → 在沙箱验证 → 输出报告。

**当前状态**：设计文档 v0.3 已定稿（2026-12-10），代码实现尚未开始。实现进度见 [开发计划](docs/development-plan.md)。

## 做什么

`sample_target` 库里某条 SQL 最近变慢了，平台自动完成：

1. **发现** — 定时采集 `pg_stat_statements`，候选池过滤、初筛、测量，找出值得优化的查询；
2. **诊断** — Agent 通过只读诊断工具（执行计划、表大小、索引、数据分布）做 tool-use 循环，判断慢的原因；
3. **生成** — 独立会话产出改动方案（建索引 / 改写 SQL），经语法校验后落库；
4. **验证** — 在沙箱副本库执行改动，采样测量耗时并比对结果集，由确定性代码判定是否达标；
5. **展示** — 网页查看每条查询的来龙去脉，并生成「原来什么问题、改了什么、效果如何」的报告。

## 设计原则

- **生产库永远只读**：平台不对生产库执行任何 DDL，优化只在沙箱验证，最终由人手动执行。
- **Agent 不负责判定**：采集、执行、测量、判定归确定性代码；Agent 只负责诊断、取证、生成与解释。
- **workflow 编排 + Agent 内核**：流程骨架是固定工作流，第 2 跳诊断必须是真正的 tool-use 循环。

## 技术栈

- Python 3.12+（依赖管理用 uv）
- FastAPI + SQLAlchemy（async）+ asyncpg
- PostgreSQL（目标库需启用 `pg_stat_statements`）
- `pglast` 校验 Agent 生成的 SQL；优化方案由 LLM 在 tool-use 循环中生成

## 目录

```
docs/        设计文档、开发计划、慢查询学习手册
scripts/     示例目标库脚本
.claude/     项目协作规范（Architecture / Code Review / TDD 技能）
```

## 文档

- [设计文档](docs/design.md) — 权威设计，v0.3
- [开发计划](docs/development-plan.md) — 做什么、按什么顺序做
- [慢查询学习手册](docs/slow-query-checklist.md) — 慢查询的迹象、原因与措施
