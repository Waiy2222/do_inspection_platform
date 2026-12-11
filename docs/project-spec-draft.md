# 企业采购异常自主调查与核验系统 · 需求草案（已废弃）

> ⚠️ **本方向已放弃**，项目改为「数据库性能巡检与优化平台」，见 [development-plan.md](development-plan.md)。
> 放弃原因：动作是枚举选择、状态可完全结构化 → 本质是固定工作流，Agent 不承重。本文档仅留作思路参考。

> **文档状态：参考草案，不是验收契约。**
> 用户 2026-11-19 明确说明：「并不是要完全按照这个做，但是大致的思路是这样的」。
> 实际开发中允许调整范围、裁剪阶段、替换技术选型，以可交付、可讲清楚为准。

**项目类型：** 个人项目 / AI Agent + Backend Engineering
**项目定位：** 面向企业采购与财务业务的自主异常调查系统
**开发语言：** Python
**预计开发周期：** 8–10 周（第一版）
**开发模式：** 分阶段 Vibe Coding，逐步实现、逐步测试、逐步完善

---

# 一、项目背景与开发目的

## 1.1 业务背景

企业采购业务通常涉及采购订单（Purchase Order，PO）、收货记录（Goods Receipt，GR）和供应商发票（Invoice）三类核心单据。

传统采购核验需要采购、仓库和财务人员人工核对：

- 采购订单中的商品、数量和单价是否正确。
- 仓库实际收货数量是否与采购订单一致。
- 供应商发票中的数量、单价和金额是否与订单一致。
- 是否存在重复发票。
- 是否存在未经审批的价格变更。
- 是否存在合同变更、审批记录缺失等问题。

传统系统通常可以通过规则引擎发现单据之间的数据差异，但对于差异产生的原因，仍然需要人工查询合同、历史记录、审批信息和其他业务资料。

例如：

采购订单约定购买 100 台服务器，单价 5000 元，总金额 500000 元。

仓库实际收货 100 台。

供应商发票显示 100 台，单价 5200 元，总金额 520000 元。

系统可以发现 20000 元的金额差异，但无法仅凭金额差异确定问题原因。

可能的情况：

1. 双方签订了有效的补充协议。
2. 采购部门发起了价格变更，但尚未审批。
3. 供应商未经批准擅自提高价格。
4. 采购订单数据没有及时更新。
5. 发票本身存在错误。

人工需要继续查询价格变更记录、合同和审批记录，才能形成可靠结论。

## 1.2 项目目标

开发一个基于 LLM Agent 的企业采购异常调查与核验系统。

系统不仅能够完成采购订单、收货记录和供应商发票的三方匹配，还能够在发现异常后，根据异常类型自主选择业务工具，查询相关资料、收集证据、调整调查路径，最终生成具有证据链的核验报告。

项目的核心不是 OCR 发票识别，而是：

**构建一个能够在复杂业务环境中可靠执行任务、动态调用工具、处理异常并保留执行轨迹的 Agent 系统。**

## 1.3 项目希望体现的能力

### Agent 工程能力

- Agent Loop 的设计与实现。
- 动态工具选择与工具调用。
- 多步骤任务规划与执行。
- 基于工具返回结果进行下一步决策。
- Context 管理和任务状态管理。
- 工具调用限制与安全控制。
- 证据整合与最终结果生成。

### 后端工程能力

- FastAPI 后端架构设计。
- PostgreSQL 数据建模与事务管理。
- Redis 异步任务调度。
- asyncio 并发处理。
- 幂等性与重复任务控制。
- 任务状态机。
- 执行日志与中断恢复。
- 权限管理与审计。
- 超时、重试、降级与异常处理。
- Docker Compose 部署。

### AI 应用能力

- PDF / Excel 文档解析。
- LLM 结构化信息提取。
- 业务规则与 LLM 职责分离。
- 业务工具设计。
- Agent 评测和 Badcase 分析。
- 结果可解释性和证据追踪。

---

# 二、项目业务范围

## 2.1 核心业务流程

系统只聚焦采购单据核验与异常调查，不开发完整 ERP。

核心流程：

1. 用户上传采购订单、收货单和供应商发票。
2. 系统解析 PDF、Excel 文件。
3. 提取结构化字段并进行数据标准化。
4. 将三类单据保存到 PostgreSQL。
5. 规则引擎执行三方匹配。
6. 如果没有异常，生成正常核验报告。
7. 如果存在异常，将异常信息交给 Agent。
8. Agent 根据异常类型选择相关业务工具。
9. Agent 查询合同、价格变更、收货明细和审批记录。
10. 根据工具返回结果决定是否继续调查。
11. 如果证据不足，创建人工补充材料请求或转人工复核。
12. 最终生成包含异常、证据、调查过程和建议的核验报告。

## 2.2 第一版必须支持的异常类型

第一版重点实现以下四种异常：

### 1. 数量异常

采购订单数量、实际收货数量和发票数量不一致。

Agent 需要查询收货明细，分析是否存在部分收货、分批收货或数量记录错误。

### 2. 单价异常

发票单价与采购订单约定单价不一致。

Agent 需要查询价格变更记录、采购合同和审批记录。

### 3. 重复发票

同一张发票被重复上传，或者不同文件对应同一张实际发票。

系统需要结合发票编号、供应商、金额、日期等信息进行重复检测，不能只依赖文件名。

### 4. 审批异常

价格变更或相关业务调整缺少有效审批。

Agent 需要查询审批历史，并结合审批状态、审批时间和业务生效时间判断是否具备有效依据。

## 2.3 第一版不做的事情

- 不开发完整 ERP。
- 不开发真实银行付款功能。
- 不自动执行付款。
- 不直接修改真实企业财务系统。
- 不训练自己的 OCR 模型。
- 不训练自己的大语言模型。
- 不开发复杂的多 Agent 协作系统。
- 不做复杂企业组织架构。
- 不为了技术展示而引入不必要的微服务。
- 暂不实现复杂知识图谱。

第一版采用模拟企业采购数据和业务 API，重点保证业务逻辑、Agent 决策和后端工程设计真实可靠。

---

# 三、技术栈

尽量使用成熟、稳定、容易学习和调试的技术。

## 3.1 后端技术

| 技术 | 用途 |
|---|---|
| Python 3.12+ | 核心开发语言 |
| FastAPI | HTTP API 服务 |
| Pydantic | 数据校验和结构化输出 |
| SQLAlchemy 2.x | ORM 和数据库操作 |
| Alembic | 数据库迁移 |
| PostgreSQL | 业务数据、任务状态、执行记录 |
| Redis | 缓存、任务协调 |
| asyncio | 异步并发 |
| HTTPX | 异步 HTTP 请求 |
| pytest | 自动化测试 |
| pytest-asyncio | 异步测试 |

## 3.2 Agent 技术

| 技术 | 用途 |
|---|---|
| DeepSeek / 兼容 OpenAI API 的模型 | LLM 推理 |
| OpenAI Python SDK | 模型接口调用 |
| Pydantic | Tool 参数和结果结构化 |
| 自定义 Agent Loop | 管理 Agent 的调查过程 |
| Tool Registry | 工具注册、描述和路由 |
| Context Manager | 管理任务上下文和调查证据 |

优先自己实现一个简单、可理解的 Agent Loop，不要一开始就依赖复杂 Agent 框架。

Agent 应支持：

- 接收用户核验任务。
- 获取初始异常信息。
- 结合当前上下文判断下一步调查方向。
- 选择工具。
- 执行工具。
- 读取结构化工具结果。
- 根据结果继续调查或结束任务。
- 生成最终结构化结论。

## 3.3 文档处理技术

| 技术 | 用途 |
|---|---|
| PyMuPDF | PDF 文本提取 |
| pdfplumber | PDF 表格提取 |
| openpyxl | Excel 文件解析 |
| Pydantic | 解析结果校验 |
| LLM | 非标准文档字段提取和结构化 |

第一版优先处理文本型 PDF 和 Excel。扫描件 OCR 作为后续扩展。

## 3.4 基础设施

| 技术 | 用途 |
|---|---|
| Docker | 容器化 |
| Docker Compose | 本地多服务启动 |
| Redis | 任务协调与缓存 |
| PostgreSQL | 持久化存储 |
| pytest | 测试 |
| Git | 版本管理 |

不需要一开始引入 Kubernetes、Kafka、微服务架构。

---

# 四、系统架构设计

采用模块化单体架构。初期不拆分微服务，但每个模块有明确的职责和接口。

```text
Frontend
   |
   v
FastAPI Application
   |
   +---- Authentication & Authorization
   +---- Document Management
   +---- Verification Task Management
   +---- Document Parsing
   +---- Business Rule Engine
   +---- Agent Investigation Engine
   |          |
   |          +---- Agent Loop
   |          +---- Tool Registry
   |          +---- Context Manager
   |          +---- Execution State
   |          +---- Evidence Manager
   +---- Report Generation
   |
   v
Infrastructure
   |
   +---- PostgreSQL
   +---- Redis
   +---- Local File Storage
   +---- LLM API
```

## 4.1 Document Management

- 文件上传、格式验证、存储、哈希计算、元数据管理、与采购业务单据关联。

## 4.2 Document Parsing

- PDF 解析、Excel 解析、结构化字段提取、日期/金额/数量标准化、完整性检查、解析失败处理。

## 4.3 Business Rule Engine

确定性业务校验：

- PO、GR、Invoice 三方匹配。
- 数量差异检测。
- 单价差异检测。
- 金额计算。
- 重复发票检测。
- 供应商匹配。
- 订单关联关系检查。

业务计算必须由 Python 代码执行，不允许直接依赖 LLM 计算金额或判定审批是否合法。

## 4.4 Agent Investigation Engine

项目核心：

- 接收异常检测结果。
- 分析异常类型。
- 选择业务工具。
- 执行多步骤调查。
- 根据工具结果调整调查方向。
- 整合证据。
- 判断调查是否完成。
- 生成结构化结论。

## 4.5 Task Management

- 创建核验任务、任务生命周期、异步调度、状态持久化、超时取消、失败处理、任务恢复、幂等控制。

## 4.6 Evidence & Audit

- 记录证据来源、关联原始业务数据、工具调用轨迹、调查过程、最终报告、人工复核操作。

---

# 五、数据库设计要求

第一版至少设计以下表：

| 表名 | 说明 |
|---|---|
| suppliers | 供应商 |
| purchase_orders | 采购订单主表 |
| purchase_order_items | 采购订单商品明细 |
| goods_receipts | 收货单主表 |
| goods_receipt_items | 收货商品明细 |
| invoices | 发票主表 |
| invoice_items | 发票商品明细 |
| contracts | 合同及补充协议 |
| price_changes | 价格变更记录 |
| approval_records | 审批记录 |
| verification_tasks | 核验任务 |
| verification_findings | 核验异常 |
| agent_execution_logs | Agent 执行日志 |
| evidence_records | 调查证据 |
| audit_logs | 操作审计 |

设计要求：

1. 主表和明细表分离。
2. 明确外键关系。
3. 关键业务字段非空约束。
4. 发票编号与供应商等字段支持重复检测。
5. 核验任务有明确状态。
6. 任务状态变更可追踪。
7. 关键数据记录创建和更新时间。
8. 采购订单、价格变更等保留版本信息。
9. 金额使用 Decimal / NUMERIC，不用浮点数。
10. 高频查询字段建立索引。

编码前先输出 ER 图和数据字典，确认后再写 ORM。

---

# 六、Agent 核心设计要求

## 6.1 第一版 Agent 工具

| 工具 | 功能 |
|---|---|
| query_purchase_order | 查询采购订单 |
| query_goods_receipt | 查询收货记录 |
| query_invoice | 查询发票 |
| query_contract | 查询采购合同及补充协议 |
| query_price_changes | 查询价格变更记录 |
| query_approval_records | 查询审批历史 |
| request_missing_documents | 请求补充缺失材料 |

可额外实现：query_supplier、query_invoice_history、compare_documents。

## 6.2 工具设计要求

每个工具必须具备：明确的功能描述、Pydantic 参数模型、参数校验、业务权限检查、异常处理、结构化返回值、调用日志、合理超时。

LLM 不能直接访问数据库，所有查询必须通过业务工具和 Repository 层完成。

## 6.3 动态调查机制

必须体现真正的 Agent Loop，而不是固定 Workflow。示例：

```text
初始异常：发票单价高于采购订单单价。
Agent 判断：需要调查价格变更。
调用：query_price_changes()
结果：发现价格调整记录，审批状态 pending。
Agent 判断：需要进一步确认价格变更是否有效。
调用：query_approval_records()
结果：审批尚未通过。
Agent 判断：是否存在已生效的补充协议？
调用：query_contract()
结果：未发现有效补充协议。
Agent 判断：调查完成，转人工复核。
```

不同异常触发不同调查路径：

- 数量异常优先查询收货记录。
- 单价异常优先查询价格变更和合同。
- 重复发票优先查询历史发票。
- 审批异常优先查询审批历史。

这些只是模型决策的业务引导，不应硬编码成固定调用序列。

## 6.4 Agent 执行约束

必须实现：最大工具调用次数、最大调查轮数、单工具超时、参数校验、工具权限控制、重复调用检测、工具失败处理、证据不足时停止调查、必要时转人工、最终结果结构化输出。

Agent 不允许：自动付款、修改采购订单、修改审批状态、绕过人工审批、编造不存在的合同或审批证据、将工具调用失败解释为业务核验通过。

---

# 七、后端工程化要求

## 7.1 异步任务系统

上传文件后 API 不应阻塞等待整个 Agent 任务完成。

```text
POST /verification/tasks -> 创建任务 -> 返回 task_id
        -> Redis / Worker -> 执行解析和核验
        -> 更新 PostgreSQL -> 用户查询任务状态
```

要求：独立 Worker、HTTP 快速返回 task_id、任务状态存 PostgreSQL、Redis 用于任务协调、支持任务查询/超时/取消/有限重试。

第一版可用 Celery + Redis 或 RQ，优先选择自己能够理解和维护的方案，不要同时引入多个任务队列框架。

## 7.2 任务状态机

```text
PENDING -> PROCESSING -> INVESTIGATING -> COMPLETED
                                      -> NEEDS_REVIEW
                                      -> FAILED
                                      -> CANCELLED
```

状态变更需合法性检查，已完成任务不能被随意改回执行中。

## 7.3 幂等性

处理：用户重复提交、相同文件重复上传、Worker 重复消费、工具重复执行、网络超时后请求重发。

通过幂等键、数据库唯一约束、状态条件更新保证任务不重复产生错误结果。

## 7.4 并发控制

处理：多 Worker 抢同一任务、多用户提交相同发票、同一 PO 被并发核验、执行期间业务数据变化。

使用数据库事务、唯一约束、乐观锁和必要的任务租约机制。不要滥用分布式锁。

## 7.5 Agent 执行记录与恢复

持久化关键事件：

```text
task/created
task/started
step/started
tool/call
tool/result
step/completed
task/completed
task/interrupted
```

服务重启后：读取执行记录 → 恢复状态 → 判断已完成步骤 → 判断未完成的工具调用 → 根据幂等性和执行情况决定恢复/重试/转人工 → 防止重复执行造成数据问题。

不需要第一版就实现完整 Event Sourcing，但需要可靠的执行轨迹和可恢复的任务设计。

## 7.6 数据一致性

- 关键业务记录保留版本号。
- 核验任务记录数据快照或版本引用。
- 识别结果是否过期。
- 重要结果保存时做一致性检查。
- 关键写操作事务原子性。

## 7.7 权限和审计

第一版简单 RBAC：Admin、Procurement、Warehouse、Finance。Agent 工具必须经过后端权限校验。记录用户操作、Agent 工具调用、核验结论和人工复核记录。

---

# 八、API 设计要求

```text
POST   /documents/upload
GET    /documents/{document_id}

POST   /verification/tasks
GET    /verification/tasks/{task_id}
GET    /verification/tasks/{task_id}/logs
GET    /verification/tasks/{task_id}/report

POST   /verification/tasks/{task_id}/cancel
POST   /verification/tasks/{task_id}/review

GET    /verification/findings
GET    /verification/findings/{finding_id}
```

统一响应结构、参数校验、统一异常处理、请求日志、合理 HTTP 状态码、OpenAPI 文档、权限验证。进度先用轮询，后续可加 SSE。

---

# 九、评测体系

## 9.1 测试数据

至少 100 条采购核验案例，覆盖：正常匹配、数量异常、单价异常、重复发票、供应商不匹配、缺少收货单、价格变更已审批、价格变更未审批、补充协议生效、工具超时、数据缺失、Agent 执行中断。

每条数据有明确的预期异常类型、预期调查方向和预期核验结论。

## 9.2 评测指标

| 指标 | 评估内容 |
|---|---|
| 异常识别准确率 | 是否正确发现业务异常 |
| 异常分类准确率 | 是否正确区分异常类型 |
| 工具选择准确率 | 是否选择合理的业务工具 |
| 证据引用准确率 | 结论是否有真实数据支持 |
| 最终结论准确率 | 是否正确判断正常、异常或待复核 |
| 任务完成率 | 是否成功完成核验任务 |
| 平均执行成本 | 每个任务的模型调用和工具调用成本 |

同时测试：重复任务提交、多 Worker 并发、工具连续超时、数据库暂时不可用、Agent 调查中断、服务重启后的任务恢复。

所有评测结果保存，方便后续优化和对比。

---

# 十、开发阶段与里程碑

严格按照阶段开发，不允许一开始生成整个项目。

## Phase 0：需求分析与技术方案（3–5 天）

交付：业务流程图、系统架构图、数据库 ER 图、异常类型定义、Agent 工具设计、技术栈确认、项目目录结构。

## Phase 1：业务数据与基础后端（1 周）

FastAPI 初始化、PostgreSQL、SQLAlchemy 模型、Alembic、Repository、业务数据初始化、核心查询 API。

验收：能通过 API 查询采购订单、收货记录、发票和合同数据。

## Phase 2：文档处理与业务核验（1 周）

PDF/Excel 上传与解析、字段提取、结构化校验、三方匹配规则、异常分类。

验收：输入三类单据，能正确识别正常情况和四类核心异常。

## Phase 3：Agent 核心开发（2 周）

Tool Registry、参数模型、Agent Loop、LLM 调用、动态工具选择、结果回灌、多步骤调查、结构化结论、调用次数限制。

验收：不同异常选择不同工具，并根据结果动态调整方向。

## Phase 4：工程化（2 周）

Redis、Worker、异步任务管理、状态机、幂等、并发控制、超时重试、执行日志、中断恢复、权限审计。

验收：多任务并发、工具异常、服务重启下任务状态正确，避免重复处理。

## Phase 5：评测与优化（1 周）

100 条案例、评测脚本、Badcase 分类、工具选择评测、证据引用评测、准确率统计。

验收：可复现评测报告，并对至少一类失败问题做优化前后对比。

## Phase 6：部署与项目打磨（1–2 周）

Dockerfile、Docker Compose、数据库/Redis/Worker 启动、环境变量、API 文档、架构图、时序图、自动化测试、演示视频。

验收：他人按 README 可在本地启动并复现核心流程。

---

# 十一、项目目录结构建议

```text
procurement-agent/
├── app/
│   ├── api/          documents.py / verification.py / reports.py
│   ├── core/         config.py / database.py / redis.py / security.py
│   ├── models/       supplier / purchase_order / goods_receipt / invoice / contract / verification
│   ├── schemas/
│   ├── repositories/
│   ├── services/     document_service / verification_service / report_service
│   ├── agent/        loop.py registry.py context.py executor.py state.py prompts.py
│   │   └── tools/    purchase_order / goods_receipt / invoice / contract / price_change / approval
│   ├── rules/        matching.py / anomaly_detection.py / duplicate_detection.py
│   ├── workers/      verification_worker.py
│   └── main.py
├── tests/            unit/ integration/ evaluation/
├── scripts/          seed_data.py
├── storage/
├── docs/             requirements.md architecture.md database.md agent-design.md
├── docker-compose.yml
├── Dockerfile
├── alembic.ini
├── pyproject.toml
├── .env.example
└── README.md
```

目录只是初始建议，应随实际依赖调整，不要为凑目录创建大量空文件。

---

# 十二、项目最终交付标准

1. 可运行的 FastAPI 后端。
2. 完整的 PostgreSQL 业务数据模型。
3. PDF / Excel 单据解析能力。
4. 三方匹配和异常识别。
5. 可动态选择业务工具的 Agent。
6. 多步骤自主调查能力。
7. 证据链和核验报告。
8. Redis 异步任务管理。
9. 幂等、并发控制和异常处理。
10. Agent 执行日志和恢复能力。
11. 权限与审计。
12. 至少 100 条自动化评测案例。
13. Docker Compose 一键启动。
14. 完整 README 和架构文档。
15. 可演示的业务场景和故障恢复场景。

---

# 十三、开发过程中的 Vibe Coding 规则

## 规则 1：分阶段开发
不要一次性生成完整项目，一次只推进一个明确的小目标。

## 规则 2：先解释，再写代码
每个功能开发前先说明：解决什么问题、为什么需要、与其他模块关系、输入输出、数据流、设计取舍。确认后再编码。

## 规则 3：避免过度设计
个人项目，优先模块化单体。不引入 Kubernetes、Kafka、多 Agent、复杂向量数据库或微服务。

## 规则 4：代码必须可解释
生成代码后解释关键代码、调用关系、数据流和异常处理，不要只输出代码。

## 规则 5：每个阶段都要运行测试
检查代码 → 运行测试 → 解决报错 → 验证 API → 更新文档。上一阶段未验收不推进下一阶段。

## 规则 6：区分真实实现与未来扩展
未实现能力必须明确标记，不能用 Mock 假装真实业务逻辑已完成。模拟数据可以，但数据关系、规则与测试结果必须真实自洽。

## 规则 7：优先培养工程能力
重点讲解：Python 异步、FastAPI 生命周期、SQLAlchemy 与事务、PostgreSQL 并发控制、Redis 与任务调度、幂等性、Agent Loop、Tool Calling、Context 管理、执行日志、故障恢复、自动化测试。

---

# 十四、Phase 0 任务清单

1. 分析采购订单、收货单和发票三方核验的真实业务流程。
2. 明确四类核心异常的判定条件。
3. 设计每类异常对应的调查路径。
4. 给出业务流程图。
5. 给出系统架构图。
6. 给出初步数据库 ER 图。
7. 解释 Agent、规则引擎、业务工具和后端服务之间的职责边界。
8. 指出目前需求中还不明确的地方。

输出后等待确认，再进入下一阶段。
