# PostgreSQL 知识整理（配合本项目）

> 给边做边学用：按「从零到项目」的顺序，大白话解释本项目用到的 PostgreSQL 概念。
> 标 **重点** 的必须懂，其余知道有这回事即可。

## 0. 全景：平台怎么用 PostgreSQL

一台本机 PostgreSQL 服务（一个「实例」）里放了好几个库，平台按阶段用不同身份连不同的库：

```
发现 / 诊断（第 1、2 跳） ──inspector_ro──►  sample_target（被巡检的业务库，只读）
平台自己存数据          ──inspector_app─►  db_inspection（元数据库，读写）
管理沙箱库              ──inspector_admin► postgres（维护库，建/删库）
第 4 跳在沙箱里验证      ──inspector_sandbox► sandbox_<task_id>（从母版克隆的临时库）
建母版 / 初始化          ──postgres 超级用户──►  psql / pg_dump 命令行
```

---

## 1. 最基础的词

| 词 | 大白话 |
|---|---|
| 实例 / 服务器 | 跑着的 PostgreSQL 服务进程，默认端口 5432 |
| 数据库（database） | 实例里的一个「仓库」，互相隔离；如 `sample_target`、`db_inspection` |
| schema | 数据库里的文件夹，用来分组表；项目里元数据库用 `inspection`，业务库用 `public` |
| 表 / 行 / 列 | 和 Excel 一样 |
| 角色（role） | 就是**账号**，带 `LOGIN` 属性才能连库；项目里的 `inspector_ro` 等四个都是角色 |
| DSN | 连接字符串：`驱动://用户名@主机:端口/库名`，如 `postgresql+asyncpg://inspector_ro@127.0.0.1:5432/sample_target` |
| 连接（connection） | 用某个角色连上某个库后的一条会话。代码里 `admin_conn`、`sandbox_conn` 就是这种连接对象 |

---

## 2. 项目里的角色和库（权限地图）

初始化脚本 `scripts/init_db.sql` 建了四个角色，规则是：**一个角色只连一类库，每个库只开给一个角色**。

| 角色 | 能连的库 | 能干什么 | 在哪用 |
|---|---|---|---|
| `inspector_app` | `db_inspection` | 读写平台元数据 | 平台主程序，`.env` 的 `META_DATABASE_URL` |
| `inspector_ro` | `sample_target` | 只读查询、看统计视图、普通 EXPLAIN | 第 1、2 跳，`TARGET_DATABASE_URL` |
| `inspector_admin` | `postgres` | 建库、删库、看 `pg_database` | 沙箱生命周期，`ADMIN_DATABASE_URL` |
| `inspector_sandbox` | `sandbox_<id>` | 沙箱里建索引、ANALYZE、跑改写 SQL、EXPLAIN ANALYZE | 第 4 跳验证，DSN 用 `sandbox_database_url()` 临时拼 |
| `postgres` | 全部 | 超级用户 | 只有初始化脚本和建母版脚本用 |

---

## 3. 权限是怎么工作的

1. **角色属性**
   - `CREATEDB`：只有 `inspector_admin` 有，才能建库。
   - `GRANT inspector_sandbox TO inspector_admin`：admin 是 sandbox 的「成员」，所以能建一个归 sandbox 所有的库。
   - `ALTER ROLE inspector_ro SET default_transaction_read_only = on`：这条连接默认只读，算第二道保险。
2. **库级连接权**
   - PG 默认所有角色都能连所有库（叫 `PUBLIC` 权限）。所以脚本先 `REVOKE ALL ON DATABASE x FROM PUBLIC` 收回，再 `GRANT CONNECT ON DATABASE x TO 某角色` 只开给一个。
3. **对象权限**
   - `GRANT SELECT ON ALL TABLES ... TO inspector_ro`：只读角色能读表。
   - `ALTER DEFAULT PRIVILEGES ...`：让以后新建的表也自动给 ro 读。
4. **配置层面**：`pg_hba.conf` 决定「谁从哪连过来要不要密码」。本机是 trust（免密），部署时再加密码。
5. **母版锁**：`ALTER DATABASE sandbox_template IS_TEMPLATE true` + `ALLOW_CONNECTIONS false` + 收回 PUBLIC，谁都连不上，只能当克隆模板。

---

## 4. SQL 的分类，以及「参数」

- **SELECT**：查询，不改数据。
- **DML**：INSERT / UPDATE / DELETE，改数据行。
- **DDL**：CREATE INDEX / ALTER TABLE / DROP 等，改结构。
- **PostgreSQL 的特点**：DDL 也能放进事务里回滚（很多数据库不行），本项目第 4 跳验证就依赖这一点。

**占位符和参数**：业务代码里的 SQL 常写 `WHERE id = $1`，`$1` 是占位符，执行时再代入真实值。这样 SQL 文本固定，只换参数，数据库可以复用「预处理」结果。

**预处理语句（prepared statement）**：先 `prepare` 让 PG 解析好 SQL、知道 `$1` 是什么类型，之后按不同参数反复执行。

---

## 5. 事务（重点，必须懂）

**一句话：事务就是草稿本 —— 改动先写在草稿上，最后一起确认或一起撕掉。**

- 不开事务：每条 SQL 自动提交，立刻生效，无法反悔（PG 和 asyncpg 默认如此）。
- `BEGIN` 翻开草稿 → 中间的 SQL 改动只有**这条连接**看得见 → `COMMIT` 确认生效 / `ROLLBACK` 全部作废。
- 草稿里有一条 SQL 报错，整本草稿进入「作废」状态，后面全被拒绝，必须先 `ROLLBACK` 或回滚到书签。
- `SAVEPOINT 名字`：草稿里夹个书签；`ROLLBACK TO SAVEPOINT 名字` 只撕到书签处，前面保留。项目每轮优化一个书签（`round_1`…）。
- **隔离级别**：`REPEATABLE READ` 表示整个事务里看到的数据是开始那一刻的快照，期间别人改数据不影响你。
- **`SET` vs `SET LOCAL`**：`SET` 对整个连接有效；`SET LOCAL` 只在当前事务有效，事务结束自动恢复。
- **asyncpg 写法**：`async with conn.transaction(isolation="repeatable_read"): ...` 进入即 `BEGIN`，正常退出 `COMMIT`，抛异常 `ROLLBACK`。

**项目里怎么用**：第 4 跳一个 task 开一个事务 → 每轮改动放进事务并设 savepoint → 在事务里 benchmark → 这轮失败就回到 savepoint → 全部结束整笔 `ROLLBACK`，再删沙箱库。未提交的 DDL 只有同连接同事务看得见，所以 benchmark 必须在事务里跑。

---

## 6. 索引与执行计划（重点）

- **索引**：像书后面的索引/目录。没有索引查一行要把整张表从头翻到尾（全表扫描）；有索引可以直接定位（索引扫描）。索引建好要维护，写数据会变慢，所以不能乱建。
- **执行计划**：数据库决定「这条 SQL 怎么查」的方案（走哪个索引、先扫哪张表、怎么连接）。可以用 `EXPLAIN 你的SQL` 让 PG 只打印计划、**不真正执行**。
- **`EXPLAIN ANALYZE`**：真正执行并给出实际耗时和行数，所以**只能在没有真实写入风险的沙箱里用**，生产只允许普通 EXPLAIN。
- **统计信息**：PG 靠表里「大概有多少行、数据分布如何」来估算计划好坏。这些数字由 `ANALYZE` 命令更新，平时 PG 自己也会在后台做。估算行数不准 → 计划差 → 慢查询。
  - `pg_class.reltuples`：表大约多少行（估算值）。
  - `pg_stat_user_tables.n_mod_since_analyze`：上次 ANALYZE 之后改了多少行，用来判断统计是否过时。
- **参数化查询的两种计划**：
  - 定制计划：每次拿真实的参数值重新选计划。
  - 通用计划：不管参数是多少，固定用一套。
  - `plan_cache_mode` 控制用哪种。项目 benchmark 里设成 `force_custom_plan`：按真实参数认真选，测出来才准。
- **项目里的三种计划来源**：
  - `prod_estimated`：用真实参数在生产库上 EXPLAIN 估算；
  - `prod_generic`：没参数时用 `EXPLAIN (GENERIC_PLAN)` 看通用计划（PG 16+）；
  - 沙箱里 `EXPLAIN ANALYZE` 得到真实执行结果。

---

## 7. PG 自带的「账本」表（系统视图/系统目录）

这些是 PG 自己维护、只读查询的元信息和统计。**只需要知道它们是什么、项目拿它干嘛，不用背 SQL。**

| 视图/表 | 是什么 | 项目用它干嘛 |
|---|---|---|
| `pg_stat_statements` | 每条 SQL 的执行统计（调用次数、总耗时、平均耗时、返回行数…），SQL 文本已把参数归一化成 `$1` | 第 1 跳发现候选慢查询 |
| `pg_stat_statements_info` | 上面统计的 `stats_reset`（上次清零时间） | 判断统计数据是否可信 |
| `pg_stat_activity` | 当前有哪些连接、在跑什么 | 看是否有长事务/阻塞（诊断工具） |
| `pg_class` | 所有表/索引的元信息，包括 `reltuples` 估算行数 | 判断表大小、统计是否新鲜、找索引 |
| `pg_stat_user_tables` | 每张表的增删改统计（`n_mod_since_analyze` 等） | 初筛判断统计是否过时 |
| `pg_statistic` / `pg_stats` | 列的数据分布统计 | 诊断参考 |
| `pg_attribute`、`pg_attrdef`、`pg_constraint`、`pg_index` | 列、默认值、约束、索引的定义 | 算 `schema_version` 指纹，检测结构变化 |

（`pg_stat_statements` 是扩展，需要 `shared_preload_libraries` 加载并 `CREATE EXTENSION`。）

---

## 8. 沙箱用到的建库/克隆操作

- **`CREATE DATABASE sandbox_7 OWNER inspector_sandbox TEMPLATE sandbox_template`**：以母版为模板，在同一台服务器上拷一份新库。母版不能有人连接。
- **`DROP DATABASE sandbox_7 WITH (FORCE)`**：删库，`FORCE` 会先强制断开所有还连着的会话。
- **`CREATE DATABASE` / `DROP DATABASE` 不能在事务块里执行**，必须单独发。
- **`pg_dump` / `psql`**：命令行工具，`pg_dump` 把库导出成 SQL 文件，`psql` 导回去 —— 建母版时就是这么从 `sample_target` 拷到 `sandbox_template` 的。
- **`ANALYZE`**：更新表的统计信息，母版建好先跑一次，沙箱里才能有靠谱的执行计划。
- **母版重建规则**：结构指纹变了立刻重建；任意一张表行数相对母版基线变化 ≥ 20% 重建。基线在建母版时记录。

---

## 9. 慢查询日志与参数

- PG 可以开着 CSV 日志，记录每条执行过的 SQL，其中带 `$1` 的会附带 `Parameters: $1 = '值'` 这样的**真实参数文本**。
- 为什么需要它：`pg_stat_statements` 里 SQL 是归一化的，拿不到真实参数值；而要复现「这条查询当时为什么慢」，得用当时的参数值去 EXPLAIN 和 benchmark。
- 项目第 1 跳读取日志文件增量抓参数样本，存进 snapshot；benchmark 时再把这些文本转成 PG 认识的值（`pg_params.py`）。

---

## 10. 各阶段用到哪些 PG 知识（对照表）

| 项目阶段 | 用到的 PG 能力 |
|---|---|
| 初始化 | 角色、GRANT/REVOKE、CREATEDB、库连接权限 |
| 第 1 跳 发现 | `pg_stat_statements`、CSV 日志、普通 `EXPLAIN`、`pg_class` / 表统计、`pg_attribute` 等算 `schema_version` |
| 第 2 跳 诊断 | `inspector_ro` 只读工具：看统计、看索引、看表大小、普通 EXPLAIN、看活动会话 |
| 第 3 跳 提方案 | 不直接碰 PG（LLM 只输出 SQL/DDL 文本） |
| 第 4 跳 验证 | `inspector_admin` 建/删沙箱库、母版克隆、`inspector_sandbox` 在事务里做 DDL、`ANALYZE`、`EXPLAIN ANALYZE`、benchmark 采样和结果集哈希 |
| 元数据存储 | 普通建表/约束/JSONB 等（SQLAlchemy + Alembic 管，和 PG 知识关系不大） |

---

## 11. 这个项目不用深入的

复制/主从、Vacuum 内部细节、锁机制的深入、分区表、扩展开发、连接池调参等 —— 现阶段知道名字就行，遇到再查。

---

## 12. 本地 psql 小抄

```sql
\l                -- 列出所有库
\du               -- 列出所有角色
\c 库名            -- 切换到这个库
\dn               -- 列出 schema
\dt               -- 列出表
\d 表名            -- 看表结构和索引
SHOW 参数名;       -- 看当前参数，如 application_name、transaction_isolation
SELECT current_user, current_database();
```
