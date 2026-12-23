# 数据库慢查询巡检与优化平台 · 设计文档

> 状态：v0.4（2026-12-21）。在 v0.3（2026-12-10）基础上合并 2026-12-11 ～ 12-21 实施阶段修订（CSV 日志参数、v1 全局串行、task / log_cursor / evidence 表、全局配置与 schema_version 实现细节、第 1 跳实现状态）。
> 本文由用户口述、AI 整理成文。**内容以用户确认为准**。
> 标记：✅ 已定（用户拍板）；⬜ 未定；💡 建议，可随时推翻。

## 一、一句话

给我自己用的 PostgreSQL 巡检工具：自动发现慢查询，判断为什么慢，尝试优化到目标效率，并在网页上生成报告，说明「改了什么、效果如何」。

## 二、一个真实场景

我的 `sample_target` 库里，某条 SQL 最近变慢了。

1. 平台每隔一段时间自动检查一次，发现它超过阈值；
2. 采集它的执行计划、表大小、现有索引和数据分布；
3. 判断原因：缺索引、统计过期、写法问题，还是数据倾斜；
4. 给出候选修改（建索引 / 改写 SQL）；
5. 在副本库里试一遍，测耗时、比对结果是否一致；
6. 没达到目标效率就再试，达到后记录结果；
7. 网页上能看到这条查询的来龙去脉，并生成一份报告：原来是什么问题、改了什么、效果如何。

## 三、链路总览（v0.3）

| 跳 | 做什么 | 谁做 | 输出去向 | 失败时 |
|---|---|---|---|---|
| 1 发现 | 采集 `pg_stat_statements` 与 CSV 慢查询日志（参数）；候选池过滤、初筛、测量 | 确定性代码（初筛拿不准的交给 Agent） | 卡片 + 快照 + 初筛结论 + evidence（`has_room` 时建 task） | 库连不上 → 记录并跳过，不影响其他库 |
| 2 诊断 | Agent 用只读诊断工具做 tool-use 循环，取证后判断原因 | Agent（工具只读） | 诊断 JSON，落库 | 计划/参数拿不到 → 按参数协议降级或待人工；产物不合法 → 回喂重试 1 次 → 待人工 |
| 3 生成 | 独立 session，只带「诊断结论 + 被引用证据 + 查询原文」产出改动方案 | Agent | 方案 JSON，经 `pglast` 校验 | 同上；越界语句连续 2 次 → 待人工 + 审计 |
| 4 验证 | 在沙箱执行改动、采样、比对结果集；代码判定并通过独立复跑复核 | Agent 操作沙箱工具，代码判定 | attempt 记录 + `final_verification` | 基础设施错自动重试 1 次；哈希不一致 → 待人工 |
| 5 展示 | 网页列表 + 按需生成报告 | 代码 | 页面/报告 | — |

架构原则：**workflow 编排 + Agent 内核**。采集、执行、测量、判定用确定性代码；诊断、取证、生成、解释用 Agent。第 2 跳必须是真正的 tool-use 循环（LLM 决定调哪个只读工具、几次、何时停），不是一次性 prompt 输出诊断。

## 四、范围与边界

### ✅ 已确定

- **只给自己一个人用**：不做登录、不做多用户、不做权限体系。
- **自动触发**：不需要手动点「开始」，平台自己发现慢查询。
- **输出**：网页能看到，并且能自己生成报告；报告内容 = 改了什么、达到了什么效果。
- **生产库永远只读**：优化只在副本（沙箱）库验证；平台判定通过也不对生产库执行 DDL，由我手动执行。
- **Agent 与代码分界**：生产库只读、不得执行 DDL；沙箱内 Agent 可通过工具执行改动；测量与判定归确定性代码，**Agent 不得判定通过**。
- **不采用多智能体角色拆分**：执行（沙箱 DDL/SQL、采样）与评测（哈希比对、降幅判定）保持确定性代码。审查 Agent 记为 v1.1 可选实验。

### 第一版明确不做（💡 可改）

- 登录、多用户、权限
- 生产库自动执行
- 多实例同时巡检（先一个库跑通）
- 定时任务的可视化配置
- 文档 RAG
- 多智能体角色拆分；审查 Agent（v1.1 用消融实验证明收益后再加）
- 沙箱子集拷贝（v1 全量拷贝，v1.1 再做）
- MCP server（Phase 5 后 / Phase 6 才做只读对外演示）
- 案例记忆与评测集：不在主流程中阻塞开发，作为 Phase 5 消融 / 外部实验台并行推进

## 五、关键决策

### ✅ 5.1 优化在哪里执行？→ A

只在副本库试，**生产库永远只读**：平台自己判定通过、直接写进报告，不进「待确认」状态；我要执行 DDL 时自己手动去生产库跑。

（B「平台挂待确认」、C「生产自动执行」都不做。）

### ⬜ 5.2 「目标效率」怎么算达标？

**只跟自己比**：同一条 SQL、同一份数据、同样的参数，优化前 vs 优化后。

- 硬门槛：结果集完全一致（哈希相同）。
- 达标：P95 耗时下降 ≥30%（💡 起始默认），或降到自定的业务阈值以下。

不跟别的查询比。一条本来就要扫 1000 万行的报表，优化 30% 就是成功；一条 5ms 的用户查询，优化 30% 没意义。具体数字开发时边测边定。

### ⬜ 5.3 多久检测一次？

💡 开发阶段 5 分钟方便调试，正式用 30 分钟。最终值开发时边测边定。

### ⬜ 5.4 没达标怎么办？

💡 最多试 3 轮（`max_rounds=3`），还不行就标记待人工，不硬凑。最终值开发时边测边定。

### ✅ 5.5 第 1 跳怎么判断「哪条查询值得优化」

**2026-12-07 修订：规则退化为只读工具，判断归 Agent。**

代码只写死三类：

1. **候选池过滤**：`queryid ≠ 0`；`calls ≥ 10`；排除 `pg_stat_statements` 自身与平台自身的查询；拿不到计划的单独处理。
2. **「明显没救」初筛**：只挡计划结构上可证明的形状（见 5.6），省一次 LLM 调用；拿不准一律给 Agent。
3. **测量与验证**：耗时采样、P50/P95、结果集哈希、是否达标。

原来 6 条判据（if-else 规则）改为 **6 个只读工具返回事实**，工具不下「有空间 / 无空间」结论：

- `collect_stats`、`explain_query`、`list_indexes`、`table_stats`、`column_stats`、`check_filter_expression`。

6 条判据保留为 **Agent 的假设树 / 提示词知识**，不是代码分支：

| 判据 | 典型结论 |
|---|---|
| 全表扫 + 低选择性过滤 | 可能缺索引 |
| 全表扫 + 每行都要用 | 无空间 |
| 函数包列（如 `date(created_at)=x`） | 改写为范围条件 |
| 前导 `%` 的 LIKE / 隐式类型转换 | 改写，或使用 `pg_trgm` GIN |
| 过滤后选择性差 | 无空间 |
| Index Scan 且扫描行数≈返回行数 | 已最优 |

理由：阈值（5% / 10–20%）随数据分布漂移；规则多了会互相打架、需要优先级表；写死太多会让 Agent 退化成执行器。

**候选排序**：`calls ≥ 10` 不变；优先按 `total_exec_time`（累计耗时），密度为辅。优化对象是「形状 + 表」而非单次执行；一次性查询（`calls=1`）被候选池挡掉；索引是表级资产，改写只对形状有效。

**密度软过滤**：`calls ÷ stats_reset 以来天数 < 1 次/天` → 标 `low_reuse`，不自动建 task，转待人工；参数照常抓取。

### ✅ 5.6 初筛规则 v1（2026-12-07 定稿）

**定位**：候选池之后、建 task 之前的确定性代码闸门；只回答「有没有救」，只挡计划结构上可证明的形状，拿不准一律给 Agent。**初筛跳过 ≠ task「无解」**。

**顺序**：先判 task 建不建（幂等规则，纯 SQL）；不建就 `not_applicable`，不花 EXPLAIN。要建才筛。

**四前提**：

- P1 计划拿得到（否则 `cannot_screen`；同一卡最近连续 3 轮快照都是 `cannot_screen` → `card.status=needs_human`，不建 task）；
- P2 单表、单扫描节点（否则 `has_room`）；
- P3 参数：无占位符 → `not_required` 照常筛；有占位符拿不到值 → 可用 `GENERIC_PLAN` 出计划（是否转人工按参数协议）；
- P4 统计新鲜：`reltuples > 0`、分析过、`n_mod_since_analyze / reltuples ≤ 10%`，否则 `has_room`。

**形状 A「已最优」→ `already_optimal`**：Index Scan / Index Only Scan；全计划无 Filter；无 Sort / WindowAgg；`temp_blks_written = 0`；平均返回行数 `rows / calls ≤ 1000`；选择性 ≤ 10%。

**形状 B「无空间」→ `no_room`**：Seq Scan / Parallel Seq Scan；无任何 Filter（含恒真也保守算有）；无 Sort / WindowAgg / Limit；输出无 min/max；除扫描 / 聚合 / Gather / Result 外无其他节点；`temp_blks_written = 0`。

**其余 → `has_room`**，建 task。

**记录**：结果写 snapshot 的 `screen_verdict / screen_reason / screen_detail`；card 仍是纯身份；初筛 EXPLAIN 记 evidence（完整版 evidence 表；`step_id` 可空，带 `run_id`/`card_id`、`plan_source`、plan hash；计划原文存 `payload` JSONB，`raw_hash` = 规范化 plan JSON 的 SHA-256；拿不到计划也记一行 `status=error`；守门跳过不 EXPLAIN 的不写）。

**阈值**（配置化）：`tiny_rows=1000`、`max_selectivity=0.10`、`stats_freshness_ratio=0.10`。

**v1 边界**：不缓存（只对「可能要建 task」的卡筛一次）；不做多表、不做 Bitmap、不做覆盖索引微优化、不做多参数采样。

**评测**：影子抽样 5% 被跳过的卡偷偷跑 Agent，测误杀率；初筛开关做消融。

## 六、运行模型与数据模型

### 6.1 实体关系

```
run（一个实例的一次巡检）
 └─ snapshot（每卡一行统计，run_id + card_id）

card（库 + queryid，跨 run 长期存在）
 └─ task（一次完整优化流程；幂等键 = card_id + schema_version）
      ├─ session（kind = diagnosis | optimize；重试可多个）
      ├─ diagnosis（结论 + 证据引用，属于 task）
      ├─ proposal（一行一个改动）
      └─ attempt（一行一轮验证；记 proposal_id、session_id、round_no）

evidence：一次工具调用一行，FK 到 card 与 diagnosis/task
```

### 6.2 card（卡片：纯身份）

- 主键 = 库 + `queryid`。同库同一查询只有一张卡，重复发现更新；不同库各一张。
- 字段：`db_id / queryid / sql_text / first_seen / last_seen / schema_version / latest_snapshot_id / latest_task_id / status（投影）/ retry_count`。
- 不存历史统计、诊断、方案。理由：观察 1:N、工作 1:M、身份 1:1，合并会丢趋势或无 task 的观察。

### 6.3 snapshot（每轮巡检的统计快照）

- 每卡每轮一条：时间、`calls`、`mean_ms`、`total_ms`、`rows`、`shared_blks_read`、`temp_blks_written`、`stddev_ms`、`min_ms`、`max_ms`。
- 另存 SQL 绑定参数（见 6.7）与初筛结果（`screen_verdict / screen_reason / screen_detail`）。

### 6.4 task（一次完整优化流程）

- 幂等键 = `(card_id, schema_version)`；每次创建 task 另有 `retry_no`（0 首次，1+ 重试 / 重跑），唯一约束 `(card_id, schema_version, retry_no)`。
- 创建策略（选 B）：同一 `(card_id, schema_version)` 只建一次自动任务，终态后不自动重建。
- 例外：失败可重试（累计上限 3，新建 task 且 `retry_no` 递增）；取消不自动重试（只允许手动重跑，详见 7.3）；手动重跑；schema 变化（新 `schema_version` 建新 task，旧版本非终态 task 置 `invalidated`）；v1.1 回归检测。
- 表字段（已建，2026-12-21）：`id`、`card_id`（FK card）、`schema_version`、`retry_no`、`status`（pending / diagnosing / optimizing / completed / unsolvable / needs_human / failed / cancelled / invalidated）、`config` JSONB、`created_at`、`started_at`、`finished_at`、`updated_at`、`lease_until`、`exec_attempts`、`error_kind`、`error_detail`。

### 6.5 session / diagnosis / proposal / attempt

- **session**：`kind = diagnosis | optimize`；可重启，重试可多个。诊断单独只读；生成 + 验证同一个 session。
- **diagnosis**：固定分类 + 一句话解释 + 证据清单（引用证据表）。
- **proposal**：一行一个「单个改动」（建索引 / 改写 SQL / ANALYZE 等）。
- **attempt**：一行一轮验证，每轮只上一个方案，多轮叠加（第 2 轮验证时沙箱里已有第 1 轮改动）。用户选 B，不做组合验证。
- **验证结果字段**：样本数、改前 P50/P95、改后 P50/P95、降幅、结果集哈希是否一致、判定（通过 / 不通过）、失败原因。样本数与预热次数做成全局配置，每轮记录实际值。
- **前后数字**：每轮 delta 存 attempt；累计效果由 attempt 推导，或完成时缓存到 task，不存两份真值。

### 6.6 run 粒度

- 一个实例的一次巡检 = 一个 run；失败按实例隔离（多实例并行的演进见 13.6，v1 先全局串行）。
- card 状态是 task 的投影，run 状态是 task 的聚合。
- run 状态：运行中 → 完成 / 部分失败 / 失败 / 取消。

### 6.7 配置冻结与参数绑定

- **配置冻结**：task 创建时把全局配置整份拷进 `task.config`；改全局只影响新任务。参数：`pass_threshold=0.30`、`warmup=3`、`samples=20`、`max_rounds=3`、工具调用上限 `8/12`、`max_sandbox_changes=3`、token / 墙钟上限、model / prompt / tool version。**v1 实现**：全局配置放代码默认值 `DEFAULT_TASK_CONFIG`（`app/config.py`，`load_global_config()` 返回独立副本；以后可替换为文件 / 表）；不放 DSN、密码、日志路径等部署配置。
- **SQL 绑定参数**：存 snapshot 的 `params` JSONB + `params_source = log_sample | synthesized | user_provided | not_required | none`；无占位符标 `not_required`。

### 6.8 状态迁移依赖的参数

task 迁移只看：`status / diagnosis_valid / category / rounds_count / last_attempt.verdict + failure_reason / final_verification.passed / budget_remaining / cancel_requested / error_kind / lease_until`。

### 6.9 schema_version 计算（2026-12-10 定 B）

- 用 `pglast` 从查询 SQL 提取涉及的（schema, 表名），只对这几张表的结构做 SHA-256。
- 取：列（名 / 类型 / 非空 / 默认值）、索引定义、约束定义；不取：oid、relpages、reltuples、统计信息。
- 对象按名字排序后拼规范化文本再哈希；附 `schema_version_algo=1`，便于换算法。
- 数据量 / `ANALYZE` / 统计更新不算变化；无关表的 DDL 不影响该卡。
- 用途：task 幂等键 = `card_id + schema_version`；结构变化 → 旧 task「已失效」。
- **实现（2026-12-21）**：`extract_table_refs` 用 pglast 收集 RangeVar（无 schema 默认 `public`，排除 CTE 别名）；`compute_schema_version` 读列（`pg_attribute` + `pg_attrdef`：名 / 类型 / 非空 / 默认值）、约束（`pg_constraint` 的 `pg_get_constraintdef`）、索引（`pg_index` 的 `pg_get_indexdef`），按 `(schema, 表名)` 排序拼规范文本后 SHA-256；表不存在记 missing 标记。`schema_version_algo` 存于 card；task 只保存冻结的 `schema_version`，不重复存 algo。

## 七、状态机与异常处理

### 7.1 状态机

```
待诊断 → 诊断中 → 优化中 → 完成
           │          │
           ├─▶ 无解    ├─▶ 无解
           ├─▶ 待人工  ├─▶ 待人工
           ├─▶ 失败    ├─▶ 失败
           └─▶ 取消    └─▶ 取消
```

- 「优化中」合并原「生成中 / 待验证 / 验证中」，轮次细节进事件日志与 attempt 表。
- 终态不可变；重试 = 新建 task（card 指向最新），不回滚旧 task。
- **只有代码能推进状态**；Agent 输出只是输入，「无解」也要代码校验证据。
- **「完成」必须经过代码独立复跑复核**（`final_verification`），Agent / 工具说通过不算。
- 失败（系统错误）与待人工（系统正常但需人判断）分开；无解 = 有证据表明没有值得做的改动。

### 7.2 终态（6 个）

| 终态 | 含义 |
|---|---|
| 完成 | 改动验证通过且复跑复核通过 |
| 无解 | 有证据表明没有值得做的改动 |
| 待人工 | 系统正常，但需要人判断（契约不合法、参数缺失、哈希不一致等） |
| 失败 | 系统错误 |
| 取消 | 用户主动取消 |
| 已失效 | schema 已变化（`schema_changed`），旧 task 不再适用 |

card 状态除「已排除（初筛）」外均由最新 task 派生。旧 `schema_version` 下未结束的 task（pending / diagnosing / optimizing）在发现阶段被标为 `invalidated`（`error_kind=schema_changed`，写 `finished_at` / `updated_at`）；已终态 task 不动。

### 7.3 异常处理（2026-12-08 定稿）

**四类「不顺利」**：业务否定 = 无解；阻塞 = 待人工；系统错误 = 失败；用户取消 = 取消。

**六个通用机制**：边界错误分类、三层重试与幂等、预算与超时、取消检查点、崩溃启动对账、清理与审计。

**重试矩阵**：

| 场景 | 自动重试 | 去向 / 说明 |
|---|---|---|
| 执行中系统错误（可重试类） | 是，总上限 3 次 | 受预算与超时约束 |
| 终态「失败」后再巡检 | 是，累计 ≤3 | 新建 task |
| 待人工 | 否 | 只允许手动重跑 |
| 取消 | 否 | **只允许手动重跑**（取消是用户主动意图） |
| 复验基础设施错 | 自动重试 1 次 | 仍错 → 失败（不进待人工） |
| 结果集哈希不一致 | 否 | 直接待人工 |
| schema 变化 | 否 | → 旧版本非终态 task 置 `invalidated`（`schema_changed`）；新 schema 建新 task |
| 进程崩溃 / 重启 | 否 | 非终态 task 统一记 `失败 / process_restart`，不续跑 |

其他默认策略：终态不可变；待人工不自动重试；崩溃后启动对账扫描未关闭的沙箱与租约（`lease_until`）。

**预算 / 轮数耗尽（2026-12-10 定 C）**：若 `final_verification.passed` → 完成；否则 → 待人工（原因 `budget_exhausted` / `rounds_exhausted`）。终态描述结果，不描述「为什么停下」。

## 八、证据表

**原则：记事实不记结论；记到能复现（SQL + 实际参数 + 库 + 时间 + PG 版本）；原文与摘要分开；失败也记。**

- 一次工具调用 = 一行证据；FK 到卡片与诊断；`payload` 用 JSONB；执行计划原文单独存，记哈希。
- **通用信封**：`evidence_id`、`run_id`、`card_id`、`tool_name / tool_version`、`called_at`、`target`（db / schema / table）、`input`（含**实际参数值**）、`status / error`、`duration_ms`、`server_version`、`payload`、`raw_ref / raw_hash`。
- **实现（2026-12-21）**：`inspection.evidence` 完整版已建（17 列：`id`、`run_id` FK、`card_id` FK、`task_id` 可空 FK、`step_id` 可空、`tool_name`、`tool_version`、`called_at`、`target` JSONB、`input` JSONB、`status` ok|error、`error`、`duration_ms`、`server_version`、`payload` JSONB、`raw_ref`、`raw_hash`；索引 card_id / task_id）。**原始计划存 DB**：初筛 EXPLAIN 写一行，`tool_name=explain_query`，`input={sql, parameters, plan_source}`，`payload={"plan": <Plan 节点>}`，`raw_hash=sha256(规范化 plan JSON)`，`raw_ref` 空；拿不到计划也记一行 `status=error`。诊断工具后续往同一张表写。

各工具要点：

- **`collect_stats`**：queryid、归一化 SQL、calls、total / mean / stddev_exec_time、min / max、rows、shared_blks_hit / read、temp_blks_written；另记 `pg_stat_statements_info.stats_reset`（累计值起点）。
- **`explain_query`**：实际参数、是否 ANALYZE、planning / execution_time；每节点 node_type / relation / actual_rows / actual_loops / rows_removed_by_filter / filter / index_cond / sort_method / buffers；**必记 `plan_source = prod_estimated | prod_generic | sandbox_analyze`**（EXPLAIN ANALYZE 是真执行，生产不能随便跑）。
- **`list_indexes`**：indexdef 原文、列 / 表达式、类型、唯一性、有效性、大小。
- **`table_stats`**：reltuples、relpages、大小、n_live_tup / n_dead_tup、last_analyze / last_autoanalyze、last_vacuum。
- **`column_stats`**：类型、n_distinct、null_frac、most_common_vals（截断）、直方图、correlation。
- **`check_filter_expression`**：Filter 原文、列、函数包列、前导 %、类型转换；附估算 / 实际行数比。

## 九、参数与验证协议（2026-12-08 定稿）

### 9.1 参数来源（✅ 2026-12-19 修订：改为 CSV 慢查询日志解析）

- **CSV 慢查询日志解析（替代原常驻 activity 采样器）**：目标库 PG 开启 `logging_collector=on`、`log_destination=csvlog`、`log_min_duration_statement`（阈值可配置：开发期 `0` 全记，正式环境按需设阈值）、`log_parameter_max_length=-1`（绑定参数不截断）。平台在发现阶段**增量读取**新的 CSV 日志行（记录文件名与字节偏移，重启后从记录位置继续；首次无记录从最新日志文件尾开始；日志路径配置化），按 CSV 中的 `query_id` 对应 `pg_stat_statements.queryid`（PG 18 已实测：csvlog 共 26 列，第 25 列为 `query_id`，第 14 列 detail 带 `Parameters:`，与 `pg_stat_statements.queryid` 一致），过滤 `database_name` 为当前目标库并排除平台自身用户；命中候选时保存**原始 SQL（带字面量）与绑定参数**。冷门/低于日志阈值的短查询抓不到参数，按 9.2 降级。
- **参数样本实现（2026-12-21）**：只收目标库、排除平台自身用户、phase 为 `statement` / `execute` 的日志行（`parse`/`bind` 不算执行）；同一 queryid 按 `(SQL, 参数文本)` 去重保留最近一次执行，每个 queryid 最多 20 组（`MAX_PARAM_SAMPLES=20`）；超限时按执行耗时排序均匀取 19 个分位点（含最快 / 最慢 / 中位附近）+ 最近一次执行。`snapshot.params = {"samples": [{sql, parameters, phase, log_time, user_name, duration_ms}, ...]}`，`parameters` 为 `{"$1": "'54321'"}` 原始文本（`statement` 行为带字面量的原始 SQL、`parameters={}`）。游标落 `inspection.log_cursor` 表（`db_id` 唯一，`file_name` + `byte_offset` + `updated_at`）。
- **原样存、原样执行**，不做「值填回 `$n` 模板」的字符串拼接；`params` 只作证据。
- 平台不再需要常驻 `pg_stat_activity` 采样协程，也不再依赖 `track_activity_query_size=16kB`（后端参数可保留）。
- 优先级：日志抓到的真实参数（`log_sample`） > 手动 `user_provided` > `none`。
- 密度软过滤：`calls ÷ stats_reset 以来天数 < 1 次/天` → 标 `low_reuse`，不自动建 task、转待人工，参数照抓。
- 无参数查询（SQL 无 `$n`）：`params_source=not_required`，照常诊断，不算「参数缺失」。

### 9.2 参数缺失时的降级

- 诊断可不绑参数，用 `EXPLAIN (GENERIC_PLAN)`（PG 16+，`plan_source=prod_generic`）。
- 有真实参数（日志抓取 / `user_provided`）则生产 `EXPLAIN` 估算（`prod_estimated`）；真实行数只在沙箱 `ANALYZE`（`sandbox_analyze`）。
- 实现（2026-12-21）：有日志参数时用 asyncpg prepare 拿参数类型，再借 PG 类型输入函数把日志文本（`'54321'` / `'{1,2,3}'` / `NULL` 等）转成绑定值后执行 `EXPLAIN (VERBOSE, FORMAT JSON)`（`prod_estimated`）；无参数时用 psql 简单协议执行 `EXPLAIN (VERBOSE, FORMAT JSON, GENERIC_PLAN)`（`prod_generic`；asyncpg 扩展协议绑值会按假值出计划，故不用）。EXPLAIN 拿不到计划 → 初筛 `cannot_screen/no_plan`，记 evidence `status=error`。
- 验证按改动类型：`add_index` / `analyze` 可用代表 / 合成参数；`rewrite_sql` **必须真实参数**，否则待人工。
- 原则修订为：**合成参数只用于结构诊断和索引类验证，不用于改写判定。**

### 9.3 验证协议

- **不回放生产历史，做受控对照**：固定参数、`warmup=3`、`samples=20`，改前 / 改后各一轮，比 P50 / P95 + 结果集哈希（同参数、规范化、多重集）。
- 1000 次执行只留 1 行汇总 + ≤5 组去重参数样本，不存逐次明细。
- `max/mean` 差距大 → 标参数敏感；v1 标「代表性验证」，不轻易自动判通过；v1.1 用 3–5 组代表参数。
- **P50/P95 来源**：发现阶段只用 `mean/stddev` 粗筛；真分位数由沙箱 benchmark 采样产生（`pg_stat_statements` 没有分位数）。

### 9.4 结果集哈希（2026-12-10 定 A）

- 目标：判定「改动前后返回的是同一批行」，多重集语义，不比较行顺序。
- 算法：每行按 SELECT 列位置规范化（NULL 独立哨兵、数字十进制精确、浮点最短往返、时间戳 UTC ISO、bytea 十六进制、JSON 键排序）→ 全部行按字节排序 → 拼接 → SHA-256。
- 行数上限配置化；超过上限 → 不自动判，转待人工；哈希不一致 → 不重试，待人工。

## 十、产物契约（2026-12-08 定稿）

Agent 输出两个 JSON，代码用 Pydantic 校验；不合法回喂重试，再不行待人工。

### 10.1 诊断 JSON（第 2 跳出口）

```json
{
  "contract_version": 1,
  "category": "missing_index",
  "summary": "orders 按 user_id+status 过滤无可用索引，Seq Scan 后 Filter 掉 90% 行",
  "evidence_refs": ["ev_..."],
  "next_action": "optimize",
  "confidence": 0.8
}
```

- 必填：`contract_version`、`category`、`summary`（≤200 字）、`evidence_refs`（非空、属于本 task）、`next_action`（`optimize` / `give_up` / `need_human`）；可选 `confidence`（只记录，不参与状态迁移）。
- **category 枚举（7）**：`missing_index` / `stale_stats` / `query_rewrite` / `param_sensitive` / `data_skew` / `no_fix` / `uncertain`。
- 校验：category 合法；`evidence_refs` 非空且存在；`no_fix` ⇒ `give_up` 且至少一条证据；`uncertain` ⇒ 不得 `optimize`；summary 非空不超长。

### 10.2 方案 JSON（第 3 跳出口）

```json
{
  "contract_version": 1,
  "kind": "add_index",
  "sql": "CREATE INDEX idx_orders_user_status_created ON orders (user_id, status, created_at)",
  "target": {"schema": "public", "table": "orders"},
  "rationale": "...",
  "evidence_refs": ["ev_..."],
  "expected_effect": "...",
  "risk": "..."
}
```

- 必填：`contract_version`、`kind`（`add_index` / `rewrite_sql` / `analyze`）、`sql`（**JSON 字符串，装完整一条 SQL**，不在 JSON 里拆结构化字段）、`target`（schema / table，与 AST 交叉核对）、`rationale`、`evidence_refs`（≥1）；可选 `expected_effect` / `risk`。
- 校验：单语句；按 kind 限类型（`add_index` = `CREATE INDEX`；`rewrite_sql` = 仅 SELECT，禁 DML / DDL / `FOR UPDATE`；`analyze` = `ANALYZE 表`）；`target` 与 AST 一致；`add_index` 只能给原查询涉及的表；rewrite 只能引用原查询的表；改动 ≤ `max_sandbox_changes=3`；沙箱 dry-run。
- 校验工具：`pglast`（PG 官方解析器绑定），不用正则。

### 10.3 失败出口

- 解析 / 类型 / 枚举 / 证据不存在 → 回喂重试 1 次 → 仍错 `待人工`（`contract_invalid`）。
- 语句类型越界连续 2 次 → `待人工` + 审计。
- 语法错 / 引用非原表 → 回喂。
- 沙箱执行报错 → 工具返回错误，Agent 自行调整。
- 超 3 次改动 → 拒绝并收尾。

### 10.4 存储

proposal 的 `sql` 用 `TEXT` 存原文，另存 `raw JSONB` 原始输出；解析结果（kind、表名）可另存列。

## 十一、沙箱（2026-12-08 定稿）

### 11.1 建法

- 模板库 + 每 task 克隆：先 `pg_dump` / restore 出 `sandbox_template`（结构 + 数据 + 扩展 + `ANALYZE`），每个 task `CREATE DATABASE sandbox_<task_id> TEMPLATE sandbox_template`。
- **模板重建（2026-12-10 定 A）**：结构变化（`schema_version` 变化）→ 立即重建；数据量变化 ≥ `template_rebuild_threshold = 0.20`（可配置，开发期校准）→ 重建。建模板时记录各表行数 / 大小作基线；提供手动重建命令兜底。20% 是待校准的初始值，不是有依据的定论。

### 11.2 回滚

- 每 task 一个事务；每轮 `SAVEPOINT round_n`，失败 `ROLLBACK TO`、通过 `RELEASE`，最后整笔 `ROLLBACK`。
- 用事务性 DDL（普通 `CREATE INDEX` / `ANALYZE`），不用 `CONCURRENTLY` / `VACUUM`。
- 错误后事务 aborted，必须退回本轮 savepoint 才能继续；savepoint 名每轮唯一。

### 11.3 benchmark

- 必须在同一连接、同一事务内跑（未提交 DDL 别的连接看不见）。
- `REPEATABLE READ`、`application_name=inspector_sandbox`、`pg_stat_statements.track=none`。
- 用 `PREPARE` 时设 `plan_cache_mode=force_custom_plan`。

### 11.4 数据量

v1 全量拷贝；子集（相关表 + 按父键级联抽样）只留配置开关，v1.1 再做。

### 11.5 角色分离

| 角色 | 连接范围 | 权限 |
|---|---|---|
| `inspector_ro` | 生产库 | `SELECT`；读 `pg_stat_statements` / `pg_stat_activity` / `pg_class` / `pg_statistic`；不带 `ANALYZE` 的 `EXPLAIN`；禁写、DDL、`ANALYZE`、`EXPLAIN ANALYZE`。第 1、2 跳用。 |
| `inspector_admin` | 只连维护库 `postgres` | `CREATE DATABASE ... TEMPLATE`、`DROP DATABASE ... WITH (FORCE)`、查 `pg_database`；禁业务表读写。沙箱生命周期用。 |
| `inspector_sandbox` | 只连 `sandbox_*` | `SELECT` / `CREATE INDEX` / `ANALYZE` / `EXPLAIN ANALYZE` / 执行改写 SQL；禁连生产、禁建删库、禁碰别的 task 沙箱。第 4 跳验证工具用。 |

- 建沙箱：`CREATE DATABASE sandbox_<task_id> OWNER inspector_sandbox TEMPLATE sandbox_template`。
- 生产库 `REVOKE CONNECT ... FROM PUBLIC`，只 `GRANT` 给 `inspector_ro`（PG 默认给 PUBLIC CONNECT）。
- 平台元数据库用独立的 `db_inspection` 库 + `inspector_app` 角色（已定，见 13.1）。

### 11.6 清理

- 正常路径：断连 + `DROP DATABASE`。
- 启动对账：扫 `sandbox_*`，超 TTL 或 task 已终态的 `DROP DATABASE ... WITH (FORCE)`。

## 十二、MCP / RAG / 评测

### 12.1 MCP

- DDL / 沙箱工具走内置 Tool Registry，不做 MCP server。
- MCP 只作**对外只读演示**：把 `list_runs / get_diagnosis / get_evidence / get_report` 等包成 MCP server，供 Claude Code 等宿主使用（stdio 或 Streamable HTTP，本地 127.0.0.1，只读角色，不暴露写工具）。位置：Phase 5 后 / Phase 6，1–2 天薄适配。

### 12.2 RAG = 案例记忆

- 语料是 `memory_cases`（历史诊断 / 方案 / 结果 / 加速比）。
- 检索优先级：同 fingerprint → 同查询形态 / 计划形状 / 表列重叠 → 向量相似（可选 pgvector）。
- 注入时标「历史参考，不是事实」，证据优先；落 `context/built` 记来源。
- 文档 RAG 价值低，不上。先做同 fingerprint 复用，再扩形态与向量。

### 12.3 评测集 + 消融

- 外部实验台，Agent 不感知。评测集 50–100 条，每条含 SQL / 实际参数 / 沙箱基线 P50-P95 / 规范化哈希 / 期望分类 / 期望结果 / 可接受方案；分开发集与留出集。
- 指标：诊断准确率、方案通过率、结果一致率、平均轮数、平均成本、误报率。
- 消融只改一个变量（有 / 无记忆、有 / 无审查 Agent、单次 vs 循环、初筛开关、压缩开关），无效也如实记录。
- 防数据泄漏：评测用例不进 `memory_cases` 或打标排除，最终数字用没跑过的留出集。

### 12.4 实现细节推迟（2026-12-10 复核）

- MCP：传输方式（stdio / Streamable HTTP）、SDK、工具参数 schema、只读角色用谁，未定。
- RAG：fingerprint 算法、`memory_cases` 字段、embedding / pgvector、top-k 与阈值、案例收录规则、注入格式，未定。
- 以上均在 Phase 5/6 再定，不阻塞第 1–4 跳。

## 十三、平台层与工程决策（✅ 2026-12-10 定稿）

### 13.1 平台元数据库

- **PostgreSQL**，不用 SQLite；**独立库 `db_inspection`**，不塞进 `postgres` 维护库；**专用角色 `inspector_app`**，与 `inspector_ro` / `inspector_admin` / `inspector_sandbox` 隔离。
- **主键 = `BIGINT GENERATED ALWAYS AS IDENTITY` 代理键**，所有元数据表统一；自然键作 `UNIQUE` 约束（card 的 `(db_id, queryid)`、task 的 `(card_id, schema_version, retry_no)`），不拿自然键当主键。理由：单机单写者、证据 / 事件表量大、调试可读。
- **schema 布局**：平台表全部放专用 `inspection` schema；连接设 `search_path=inspection,public`，`public` 不放平台表。
- **表清单（16 张）**：`target_db`、`run`、`card`、`snapshot`、`log_cursor`、`task`、`session`、`diagnosis`、`proposal`、`attempt`、`evidence`、`event`、`sandbox`、`memory_cases`、`report`、`llm_usage`；Alembic 另建 `alembic_version`。**已建（2026-12-21）**：`run`、`card`、`snapshot`、`log_cursor`、`task`、`evidence`；`log_cursor` 为实现日志增量读取新增。
- **字段级设计在实施时逐表确定**：已完成 run / card / snapshot / log_cursor / task / evidence；`report` 是否独立表、`final_verification` 放哪、`sandbox` 登记表形态、`event` 表形态仍推迟。已定：全局配置 v1 放代码默认值（`DEFAULT_TASK_CONFIG` + `load_global_config()`，以后可换文件 / 表）；原始计划存 DB（`evidence.payload` JSONB + `raw_hash`），不落文件。
- **被巡检库登记**：v1 的 DSN 写 `.env`（已 gitignore），启动时读入；v1 只接 `sample_target`；`target_db` 表暂不使用或只存非敏感元信息。接第二个库 / 网页加库时升级为「表存元信息 + 密码走环境变量」。

### 13.2 代码目录分层（选 A：技术分层）

```
app/
├─ api/          # FastAPI 路由、请求/响应模型（不含业务判断）
├─ service/      # 用例编排，每个跳一个模块
├─ domain/       # 纯逻辑：状态机、初筛、指纹、判定、契约（零 I/O）
├─ agent/        # tool-use 循环、prompt、session
├─ tools/        # 工具注册表 + 每个工具一个文件
├─ infra/        # 目标库连接、沙箱执行、LLM 客户端、元数据库适配
├─ db/           # ORM 模型 + Alembic 迁移
└─ config.py
tests/  scripts/  alembic/  docs/
```

- 依赖方向：`api → service → domain`；`infra` 由 service 注入；`domain/` 禁止 import asyncpg / httpx / LLM。

### 13.3 定时触发（选 A，后接 B）

- **A（已实现，2026-12-21）**：CLI 入口 `python -m app.cli run` 跑一次巡检；打印 `run #id status: candidates=.. snapshots=.. tasks=.. failed=..`；退出码 0 成功 / partial_failed、1 失败、2 已有巡检占用；用全局 `pg_try_advisory_lock` 防重入。
- **B**：再加进程内 APScheduler 定时调用同一入口；防重入——上一轮未完成不触发。
- Windows 计划任务作备选；外部队列排除。

### 13.4 LLM 与预算

- **DeepSeek API**（OpenAI 兼容，支持 function calling）；封装 `infra/llm/` 客户端抽象，换家只改配置 `base_url` + 模型名。备选 Claude API、其他 OpenAI 兼容服务；本地 Ollama 不推荐。
- **计量**：`llm_usage` 表，每次调用一行（model、input / output tokens、费用、耗时、task_id / session_id）。预算结构：每 task token 上限 + 每 session 工具调用轮数上限 + 墙钟上限；费用 = token × 可配置单价。具体数字开发时定。
- **超限收尾（选 C，见 7.3）**：若 `final_verification.passed` → 完成；否则 → 待人工（`budget_exhausted` / `rounds_exhausted`）。

### 13.5 事件日志与恢复（选 B：精简事件溯源，参考 deepseek-harness）

- `event` 表 = 仅追加会话 / 任务事件日志：`session_id`、`seq`（每会话连续，`UNIQUE(session_id, seq)`）、`event_type`、`payload JSONB`、`event_schema_version`；只 INSERT，不 UPDATE / DELETE（TTL 除外）。**LLM 消息历史从日志派生，不单独存。**
- 事件词汇：`task/created`、`task/status_changed`、`session/started`、`context/built`、`llm/request`、`llm/response`（带 usage）、`tool/call`、`tool/result`、`diagnosis/produced`、`proposal/produced`、`attempt/recorded`、`task/finished`、`task/recovered`。
- **检查点 fail-closed**：调 LLM / 执行顶层工具前，先 COMMIT 未落库事件；提交失败则不调用。
- `task.status` 等是投影，与事件在同一事务更新；唯一写入口。
- **规则「模型可见即已记录」**：每次 LLM 请求的 system prompt、消息、工具 schema 先落 `context/built`，再调用。
- **崩溃恢复**：启动扫描非终态 task，追加合成收尾事件（未闭合 `tool/call` → unknown），按已定规则落 `失败 / process_restart`；不重写历史、不续跑。
- **运维日志**：Python logging 轮转（控制台 + 按天文件，保留 7 天），与 `event` 表分工。
- 不抄 dsh 的 JSONL / zstd、写后批处理、文件代际迁移。

### 13.6 并发与防重入（✅ 2026-12-19 修订：v1 先串行）

**v1 采用全局串行**：

- 同一时刻只允许一个 run；run 内一次只处理一个 task（一个沙箱）。
- 定时触发撞上运行中 → 跳过并记日志，不补跑；手动 CLI 撞上 → 报错退出。
- 用全局 PostgreSQL advisory lock 防重入；每 task 另用 advisory lock / lease 占住，第二个写者拒绝；`max_concurrency=1` 配置化。
- **为什么先串行**：v1 单库单人、没有吞吐诉求；沙箱 v1 全量拷贝、LLM 有预算与限流，并发会争抢磁盘 IO / PG 连接与 CPU / LLM 配额，还会让 benchmark 测量被邻居干扰而失真；并发写 `run / card / event / 预算` 会显著增加复杂度。
- 业务用户并发执行查询不受影响。`pg_stat_statements` 按 `(userid, dbid, queryid)` 分行，同一 `queryid` 的多行在写库前按 queryid 聚合（先排除平台自身 userid），合并后的统计写入 `snapshot`，`card` 仍按 `(db_id, queryid)` 唯一。

**未来多库（v1.1+）演进方向（现在不实现）**：

- 环境隔离（每 task 独立沙箱、独立连接）保证并行时「不写坏」，但不能消除共享资源争抢（磁盘 IO、PG 连接与 CPU、LLM 限流与预算）。
- 发现阶段（读统计 → 候选池 → 初筛 → 写 card/snapshot）只读、轻量，可按库并行。
- 执行/验证阶段（task → LLM → 沙箱）受全局 `max_concurrency` 以及令牌桶 / 连接配额 / 沙箱配额限制。
- 锁粒度由全局降为按库 / 按 task，撞车判定按库进行。
- 数据库层兜底：唯一约束 + `INSERT ... ON CONFLICT DO UPDATE`（upsert）。

### 13.7 前端、页面与报告

- **技术栈**：FastAPI + Jinja2 服务端渲染，少量原生 JS / HTMX，无前端构建链；v1.1 可换 React 重做展示层。
- **页面（3 个）**：任务列表 / 任务详情 / 独立报告页；系统状态先并入列表页底部。
- **报告导出**：报告页 HTML 为主（浏览器打印可存 PDF）；另提供「下载 Markdown」按钮。v1 不引入 Playwright / WeasyPrint。
- **报告生成（选 A：纯模板）**：代码把结构化结果填进固定模板（问题、改动、改前 / 改后 P50/P95、降幅、结果集哈希一致），不经过 LLM；报告文字与结构化结果同时存。

### 13.8 数据保留、时区、采样、部署与测试

- **数据保留（选 A）**：v1 永久保留；提供 `python -m app.cli prune --before <日期>` 手动清理命令兜底；数据量大后再升级分层 TTL。
- **时区（选 A）**：所有时间字段用 `timestamptz`，底层统一 UTC；展示层转 Asia/Shanghai；代码里禁止存本地墙上时间。
- **日志参数读取（选 A，2026-12-19 修订，2026-12-21 更新）**：平台发现阶段增量读取目标库 CSV 日志文件；不再需要进程内后台采样协程；游标持久化到 `inspection.log_cursor`（`db_id` 唯一，`file_name` + `byte_offset` + `updated_at`），首次无记录从最新文件尾开始，之后从记录位置继续。日志文件路径走配置（本机 `data/log/postgresql-*.csv`），`params_source` 新值为 `log_sample`（`snapshot` 的 CHECK 约束已迁移）。
- **初始化与部署（选 A+C）**：开发期本地运行（scoop PG + `.venv`）；`scripts/init_db.sql`（建库 / 角色 / 权限）+ `scripts/init_inspection_db.sql`（schema / 扩展）+ README；仓库保留 `docker-compose.yml` 作 v1.1 一键演示 / 部署（需 Docker Desktop，届时迁移或重灌 `sample_target` 数据）。
- **测试（1A + 2A）**：TDD 红-绿-重构；分层渐进——纯逻辑单测 + 真实 PG 集成优先，Agent Loop 用 mock LLM，API / 端到端后补；测试库用本机 PG 专用库（`db_inspection_test` / `sandbox_test`），测试前清空重建，与 `sample_target` 物理隔离；Docker 就绪后可平滑升级 testcontainers。绝不 mock：PG 执行计划 / DDL 行为、生产 / 沙箱连接边界、结果集比对语义、事件 seq 连续性。（2026-12-21 现状：纯逻辑单测 + 真实本机 PG 集成测试；集成测试直连 `db_inspection`（外层事务回滚）与 `sample_target`（只读；标记查询会留在 `pg_stat_statements`）；专用测试库尚未拆出。）

### 13.9 已解决的设计缺口

- `schema_version`：见 6.9（pglast 提取涉及表，对表结构做 SHA-256）。
- 结果集哈希：见 9.4（排序后整表 SHA-256，多重集语义，超行数上限转待人工）。
- 全局 task 配置：v1 放代码默认值（`app/config.py` 的 `DEFAULT_TASK_CONFIG` + `load_global_config()`），建 task 时整份冻结进 `task.config`；后续可替换为文件 / 表。
- 原始计划存储：v1 存 DB（`evidence.payload` JSONB）+ `raw_hash`（规范化 plan JSON 的 SHA-256），不落文件。
- 失败重试 / 失效：仅 `failed` 自动重试累计 ≤3，新建 task 且 `retry_no` 递增；`cancelled` 不自动重试（只允许手动重跑，7.3）；`schema_version` 变化时旧版本非终态 task 置 `invalidated / schema_changed`，终态不动。
- `cannot_screen`：同一卡最近连续 3 轮快照都是 `cannot_screen` → `card.status=needs_human`。
- 仍推迟：5.2 达标线 / 5.3 频率 / 5.4 轮数最终数字（先用 30% / 5 分钟 / 3 轮，开发期校准）；prompt 内容与 token 数字；RAG / MCP 实现细节（Phase 5/6）。

## 十四、实现状态与下一步（2026-12-21）

**第 1 跳「发现」已闭环（实现）**：

- 读取层：`pg_stat_statements` 读取 + 完整性校验 + 按 queryid 聚合；CSV 日志解析 / 增量读取 / 游标落库；EXPLAIN（真实参数 `prod_estimated` / `GENERIC_PLAN` `prod_generic`）+ 表统计；`schema_version`（pglast）。
- 纯逻辑：候选池过滤与 `low_reuse`；日志参数匹配（≤20 组去重、耗时代表）；初筛（形状 A / B、P1–P4）；单卡守门 / 重试 / 初筛映射。
- 落库与入口：`app/service/discovery.py` 编排；表 `run / card / snapshot / task / log_cursor / evidence` 已建；`python -m app.cli run` + 全局 advisory lock；目标库不可达 / 单卡失败分别记 `failed` / `partial_failed`。
- 测试：纯逻辑单测 + 真实本机 PG 集成测试，覆盖正常流程及 `already_optimal` / `no_room` / `low_reuse` / `log_sample` / `cannot_screen` 3 轮 / `failed` 重试 / schema 失效 / `partial_failed`。

**第 2 跳前置计划表（2026-12-21 排定）**：

发现阶段目前把异常状态只写在 `run / card / task / snapshot / evidence` 的状态字段里（投影 + 现场证据），还没有事件真源和运维日志；以下先在进入第 2 跳主体前补齐：

| 顺序 | 任务 | 内容 | 状态 |
|---|---|---|---|
| 0.1 | 建 `event` 表 + 事件写入 | append-only 业务事件真源（设计 13.5：`event_type`、`payload JSONB`，会话事件后续带 `session_id` + 连续 `seq`）；run / card / task 状态与事件同事务更新，状态字段作为投影；补 run / card / 发现阶段的事件词汇（如 `run/started`、`run/finished`、`task/created`、`task/status_changed`、`task/finished`、`task/recovered` 等） | 计划 |
| 0.2 | 配置 Python logging 运维日志 | 控制台 + 按天文件保留 7 天（设计 13.8）；目标库连接 / 读取失败、日志目录读失败、单卡 `candidate_failed` traceback、校验行级问题明细进运维日志（与 `event` 表分工） | 计划 |
| 0.3 | 发现阶段异常接入事件 / 运维日志 | run `failed / partial_failed`（含 `error_kind / error_detail`）、card `excluded / needs_human`（`low_reuse`、`cannot_screen` 连续 3 轮、`retry_limit_reached`）、task `created / invalidated(schema_changed)` 写事件；`ValidationIssue` 行级问题持久化（事件 payload 或 run 摘要）不再丢失 | 计划 |
| 0.4 | 异常处置修正 | `cancelled` 不再自动重试，只允许手动（对齐设计 7.3；`_RETRYABLE_STATUSES` 只留 `failed`）；后续用 `error_kind` 区分可重试 / 不可重试的 `failed` | 计划 |
| 0.5 | 人工动作与对账（可与状态机并行） | 手动动作入口（重跑 / 标记已处理 / 强制跳过 `low_reuse` / 重试耗尽后手动新建 task）；启动 / 下次运行对账把僵死 `running` run 与非终态 task 收敛为 `failed / process_restart`（不续跑）；`lease_until` 续租与过期回收 | 计划 |

**后续阶段**：

1. 第 2 跳「诊断」：task 状态机推进、`session` / `diagnosis` 表、DeepSeek 客户端、tool-use 循环、6 个只读工具（`evidence` 表与前置 0.1 事件表已就绪）。
2. 第 3 跳「生成」：方案 JSON 契约 + `pglast` 校验。
3. 第 4 跳「验证」：沙箱模板 / 克隆、benchmark、结果集哈希、`attempt` 表。
4. 第 5 跳「展示」：`report` 表、FastAPI + Jinja2 三页、HTML / Markdown 报告导出。
5. 平台层：APScheduler 定时触发、`prune` 命令、启动对账（与 0.5 合并）。
6. Phase 5/6：评测集 / 消融、RAG（`memory_cases`）、MCP 只读演示。
7. 测试 / 部署补齐：`db_inspection_test` / `sandbox_test` 专用测试库、`docker-compose.yml`。
