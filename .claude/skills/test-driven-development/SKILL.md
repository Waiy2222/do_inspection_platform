---
name: test-driven-development
description: Use when writing or changing any code in the PostgreSQL slow-query inspection platform — new tool, new collector, new state transition, fingerprint or comparison logic, prompt change. Enforces red-green-refactor and defines the test pyramid for pure logic vs sandbox execution vs Agent loop, plus what must never be mocked.
---

# TDD 工作流 · 数据库性能巡检与优化平台

默认栈假设：pytest + pytest-asyncio + testcontainers（真实 PostgreSQL）+ 对 LLM 客户端做接口级 mock。
先确认项目实际测试工具与 ORM 形态（同步/异步尚未拍板），再适配；原则不变。

## 1. 硬性循环（不可跳过）

1. **红**：先写一个失败的测试，运行、**亲眼确认它因为预期原因失败**（不是 ImportError/语法错）。
2. **绿**：写能通过的最小实现，不提前加需求。
3. **重构**：测试保持绿的前提下清理结构。
4. 每一步单独提交节奏，不要「写完一大坨再补测试」。

禁止行为：
- 为了让测试过而修改断言或删测试（除非断言本身写错了，且要说明理由）。
- 先写实现再补测试并声称是 TDD。
- 用 `assert True` / 只断言不抛异常这类空测试凑覆盖率。

## 2. 本项目的测试分层

### 第 1 层：纯函数（核心，占比应最大）

无 I/O、毫秒级。这是整个平台正确性的地基：

- **指纹归一化**：同一条查询在参数、空白、大小写、注释、`IN` 列表长度变化下 fingerprint 不变；语义不同的查询 fingerprint 必须不同。用参数化表驱动，每个用例标注业务含义。
- **结果集比对**：列顺序无关、NULL、类型转换、浮点格式化、无 `ORDER BY` 的不稳定排序。**必须覆盖"看起来相同但实际不同"和"看起来不同但实际相同"两个方向**。
- **耗时判定**：分位数选择、采样不足、预热缺失时不得判通过。
- **任务状态机**：每个合法转换各一例，每个非法转换必须抛异常。
- **配额/令牌桶决策**：给定容量、速率、当前计数，判断放行/拒绝/等待。
- **SQL 语句分类与白名单**：多语句、注释包裹、`;` 拼接、大小写变体都算进去。

要求：这一层行覆盖率 ≥ 90%，测试名必须表达业务含义：
`test_fingerprint_ignores_literal_list_length`、`test_write_statement_targeting_production_is_rejected`

### 第 2 层：沙箱执行器集成测试

- 用 testcontainers 起**真实 PostgreSQL**，不要用 SQLite 替代。要测的就是 PG 的执行计划、DDL 行为、`statement_timeout`、`pg_stat_statements`。
- 覆盖：建索引成功 / 失败清理 / 重复建索引幂等 / 超时中断 / 连接池耗尽。
- 每个测试独立 schema 或独立事务回滚，**不允许测试之间共享脏状态**。
- 明确断言"写操作不会落到生产连接"——这是安全红线，必须有专门用例，不能靠 review。

### 第 3 层：调度与并发

- 令牌桶：给定 QPS 上限，实测并发调用不被突破。
- 连接配额：多个实例并发采集，各自连接数不超上限。
- 幂等：同一 fingerprint 并发提交，只生成一个任务。
- lease 过期：Worker 崩溃后任务可被重新领取。
- 故障隔离：一个实例不可达，其他实例照常完成。
- 时间相关逻辑注入时钟，**不读系统当前时间**。

### 第 4 层：Agent Loop 与 LLM 相关

- **默认 mock**：LLM 客户端抽成接口，固定响应，CI 不依赖网络和 token。
- 必须覆盖：
  - 模型返回非法 JSON / 缺字段 → 走降级路径而非崩溃
  - 模型超时 / 429 → 重试上限与最终 `NEEDS_REVIEW`
  - 模型生成幻觉 DDL（不存在的列、危险语句）→ 被白名单拦下，不执行
  - 模型声称"已优化"但验证未通过 → 以确定性验证结果为准
  - 达到最大轮数 / token 预算时正常终止，不无限循环
- 事件日志断言：一次 Loop 跑完，`seq` 连续、`tool/call` 与 `tool/result` 配对、`context/built` 可查。
- **不要**在常规 CI 里调用真实模型。

### 第 5 层：API 契约测试

- FastAPI `TestClient` 覆盖请求校验、错误码映射、鉴权。
- 重点测高危输入：非法 DSN、写语句、超长 SQL、端口扫描式 host、密码回显。
- 实例新增/修改/删除、巡检触发是否写审计日志。

### 第 6 层：端到端 eval（手动或单独流水线）

- 真实 PostgreSQL + 真实模型，跑固定的慢查询样本集（如 IMDB sample 造出的 10–20 条典型慢查询）。
- 记录：成功率、平均加速比、平均迭代轮数、token 成本。**每次 prompt 或工具契约变更必须重跑并对比基线。**
- 这不是 CI 门禁，但结果要存档，是简历里数字的来源。

## 3. 测试数据与夹具

- 慢查询样本、DDL、执行计划原文放 `tests/fixtures/`，文件名说明用途。
- 用 fixture/factory 构造实例、查询、任务，不要让测试共享可变全局状态。
- 固定随机种子；采样、分位数相关断言用注入的数据而非真实计时抖动。
- 样本数据里不得出现真实密码、真实业务数据。

## 4. 绝不能 mock 的东西

| 对象 | 原因 |
|---|---|
| PostgreSQL 行为（执行计划、DDL、`statement_timeout`） | 测的就是 PG 语义，替身会给出假绿 |
| 结果集比对的真实语义 | 这是验证成功的唯一裁决，必须用真实数据跑 |
| 生产/沙箱连接边界 | 安全红线，必须用真实连接池验证拒绝路径 |
| 事件日志的 seq 连续性 | 回放与审计依赖它 |

可以且应该 mock：LLM 客户端、外部计时（注入时钟）、网络故障（用一个会抛异常的 adapter，而不是打真网络）。

## 5. 提交前自检

- [ ] 新行为有对应用例，且先失败后通过
- [ ] 纯函数层覆盖率没有下降
- [ ] 没有测试依赖网络、真实 LLM、系统时间、执行顺序
- [ ] 「写操作打到生产连接必须报错」这类安全用例存在且通过
- [ ] PG 相关测试用的是真实 PostgreSQL，不是 SQLite
- [ ] 失败信息能直接定位到业务原因（是哪个 fingerprint、哪次比对、哪个状态转换）
- [ ] 改动 prompt / 工具契约时已重跑 eval 并记录对比
