---
name: backend-architecture
description: Use when designing, restructuring, or reviewing the backend of the PostgreSQL slow-query inspection platform — module boundaries, production/sandbox separation, deterministic-vs-LLM split, tool registry, concurrency limits, task state machine, and audit event log. Invoke before adding a new module, tool, endpoint, or queue, or when a change starts leaking logic across layers.
---

# 数据库性能巡检与优化平台 · 后端架构约束

项目背景：持续巡检多个 PostgreSQL 实例，采集慢查询，由 Agent 生成优化方案（索引 / SQL 改写），在沙箱中验证「耗时下降 + 结果一致」，产出待人工评审的报告。**生产库只读，任何写操作只进沙箱。**
默认技术栈假设：Python 3.12 / FastAPI / Pydantic v2 / SQLAlchemy 2.x + asyncpg / PostgreSQL / Redis / pytest。
若项目的实际选型（同步 vs 异步 ORM、队列实现、LLM 提供方）还没拍板，**第一条动作是确认决策状态，不要按本文假设硬编码**——那些是开发计划里的 D1/D3/D6 待决项。

## 1. 分层与依赖方向

```
api/           HTTP 路由、请求/响应模型、鉴权 —— 不含业务判断
service/       用例编排（一次巡检 / 一次诊断 = 一个用例），事务边界在这里
domain/        指纹归一化、任务状态机、验证判定、配额决策 —— 纯逻辑，不 import 任何 I/O
infra/         业务库、目标实例连接池、沙箱执行器、Redis、LLM 客户端
```

- 依赖只能单向：`api → service → domain`，`infra` 由 service 通过接口注入。
- **禁止**：`api/` 直接拼 DSN 调 `asyncpg`；`domain/` 里出现 `asyncpg`/`redis`/`httpx`/LLM 调用；一个函数同时做「连目标库取数 + 判断 + 落库」。
- 新增一个 Agent 工具时，默认只应该改 `domain`（若有判定逻辑）+ `infra/tools/` 下新增文件 + 注册表，而不是改 Agent Loop 主干。若需要改主干，先说明为什么工具契约不够。

## 2. 核心架构决策：确定性代码与 LLM 的边界

这是本项目最重要的设计，评审时优先守护。与「让模型判断对错」相反——**凡是能算的，都不交给模型**。

| 职责 | 归属 | 理由 |
|---|---|---|
| 采集 `pg_stat_statements`、解析、入库 | 确定性代码 | I/O + 数据处理，模型不参与 |
| 查询指纹归一化、去重、幂等键 | 确定性代码 | 同一条查询必须稳定映射到同一 fingerprint |
| 调度：令牌桶、连接配额、优先级、背压 | 确定性代码 | 资源上限必须精确，不能靠模型"自觉" |
| 验证判定：耗时是否下降、结果集是否一致 | 确定性代码 | 这是"方案是否成功"的**唯一**裁决者 |
| 生成诊断假设（缺索引 / 统计过期 / 写法问题） | LLM | 需要跨证据推理，是模型擅长区 |
| 生成 DDL / 改写 SQL | LLM，但输出必须结构化 | 生成物是待评审建议，不是执行指令 |
| 写风险说明、给评审人的自然语言解释 | LLM | 只做表达，不做判定 |
| 判断"这个索引方案可行" | **不归 LLM** | 由沙箱实测结果决定 |

三条红线：

1. **生产库只读。** 不只靠代码约定，要在连接层强制：只读账号 / `default_transaction_read_only=on` / 语句白名单。任何写语句打到生产连接上必须是显式错误，而不是被"记得别这么写"兜住。
2. **LLM 生成的 SQL / DDL 不得直接执行。** 必须经过：解析 → 语句类型白名单 → 对象名校验（列/表真实存在）→ 只进沙箱 → 沙箱实测。直接 `exec()` 模型输出视为事故。
3. **验证结论由确定性代码给出。** `validations.passed` 只能由「前后耗时对比 + 结果集哈希」计算，LLM 报告里写「我已经优化好了」不构成任何证据。

## 3. 工具契约与注册表

Agent 的工具集（`get_execution_plan` / `get_table_stats` / `sample_data` / `list_indexes` / `create_index_sandbox` / `benchmark` / `compare_result_sets` …）：

- 每个工具定义 Pydantic 入参/出参模型，**禁止裸 dict 跨层传递**。
- 每个工具显式声明：`read_only: bool`、作用目标（生产 / 沙箱）、超时、幂等键生成方式。
- 写类工具（建索引、删索引）只能以沙箱连接执行；注册表加载时校验，工具层再校验一次——**两层都要有**，不能只靠注册。
- 工具内部禁止 `except Exception: return "失败"`。失败要区分为可重试（超时、连接抖动）与不可重试（语法错误、对象不存在），并把结构化错误交回 Loop。
- 长结果（执行计划原文、样本数据）只返回引用 + 摘要，正文落 `evidence_blobs`，不要塞进事件 payload 和模型上下文。

## 4. 数据与数值

- **耗时**：一律毫秒整数，禁止用平均耗时做验证依据；用分位数（至少 p50/p95，多次采样）。比较前要声明采样次数与预热策略。
- **结果集比对**：不能只比行数，必须比内容哈希；哈希前要处理列顺序、NULL、类型转换、浮点格式化与无 `ORDER BY` 的不稳定排序。比对规则本身要有单测。
- **SQL 文本**：保留原文用于展示，归一化文本用于指纹，两者分字段存。指纹算法变了要能识别版本（加 `fingerprint_version`），否则历史任务会对不上。
- **数值与精度**：行数、字节数、耗时在 PG 侧用 `bigint`/`numeric`；Python 侧不要把 `numeric` 转 `float` 再比较。耗时统一毫秒整数。
- 时间统一 UTC 存储，展示层再转本地时区。

## 5. 接口与错误

- 请求/响应使用 Pydantic 模型。**DSN 属于高危输入**：掩码回显、加密存储、禁止进日志。
- 领域异常（`TargetUnreachable`、`SandboxUnavailable`、`UnsafeStatement`、`InvalidTransition`）在 `domain/` 定义，由 `api/` 映射成 HTTP 状态码。
- 任务状态机集中在一处实现：`PENDING → RUNNING → (VALIDATING) → DONE | FAILED | CANCELLED | NEEDS_REVIEW`。非法转换要抛异常并有测试，禁止各模块各写一遍 `if status == ...`。
- 巡检是 30–60 分钟的长任务：HTTP 只负责提交与轮询，不阻塞等待。外部调用（目标库、沙箱、LLM、Redis）超时必须显式设置，重试有上限和退避。
- 部分成功必须能被表达（`partial` / 逐实例状态），不要用整体成功掩盖某个实例失败。

## 6. 配置与密钥

- 全部走 `pydantic-settings`（已存在的 `app/config.py`），启动时校验缺失项并 fail fast。
- 目标实例 DSN 加密存库（密钥走环境变量），`.env` 进 `.gitignore`，提供 `.env.example`。
- 模型名、temperature、并发上限、采样次数、`statement_timeout`、队列容量都是配置项，不写死在代码里。
- 新增配置项必须同时更新 `.env.example`。

## 7. 可观测性（简历里的加分项）

- **Session 事件日志是唯一真源**：`seq` 连续、只追加、模型消息历史从日志派生而不单独存。回放即可重建一次诊断过程。
- 全链路带 `inspection_run_id` / `task_id` / `session_id`。
- 每次诊断必须能回答：取证用了哪些工具、上下文由什么组成（`context/built` 记录 token 数）、LLM 每步耗时与 token、沙箱执行了什么、验证前后耗时与哈希、最终裁决与原因。
- `llm_usage` 单独落表：模型、token、成本。这是简历里「成本 / 加速比 / 成功率」指标的来源，设计时就留好字段。

## 8. 架构评审自检清单

改完一个模块后逐条过：

- [ ] 有没有业务判断落在 `api/` 或 `infra/`？
- [ ] `domain/` 是否仍然零 I/O 依赖、可被纯单测覆盖？
- [ ] 是否存在任何路径能让写语句打到生产连接？注册表和工具层是否都挡了？
- [ ] LLM 输出是否经过解析与白名单，是否可能被直接执行？
- [ ] 「方案是否成功」是否只由确定性验证代码决定？
- [ ] 新增逻辑是否可以用「加一个工具」而非「改 Loop 主干」完成？
- [ ] 新增外部调用是否有超时、重试、失败降级路径？
- [ ] 任务状态流转是否走了唯一的状态机实现？
- [ ] 新配置项是否进了 settings 和 `.env.example`？
- [ ] 审计事件是否足够复盘一次诊断（含 `context/built`）？
