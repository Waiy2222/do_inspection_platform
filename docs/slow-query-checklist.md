# 慢查询：迹象、原因、措施（学习手册 v0.1）

> 用途：先人肉排查 10 条慢查询，再把过程抽象成 agent 的假设树和工具集。
> 这份手册是你自己的学习笔记，随时改。

---

## 一、三个层次看「迹象」

### 1. 系统层：`pg_stat_statements` 里看什么

| 字段 | 含义 | 什么算异常 |
|---|---|---|
| `calls` | 被调用次数 | 非常大（几十万）→ 单次再快也值得优化 |
| `mean_exec_time` | 平均耗时 | 高 → 单次慢 |
| `total_exec_time` | 累计耗时 = mean × calls | 排前列 → 拖累整个系统 |
| `rows` | 返回行数总和 | 与 calls 的比值异常（一次返回几十万行）→ 查询本身有问题 |
| `shared_blks_hit` / `shared_blks_read` | 缓存命中 / 磁盘读 | read 占比高 → 缓存没命中，数据量大或重复扫 |
| `temp_blks_written` | 排序/哈希落盘块数 | 大于 0 → `work_mem` 不够或排序数据太大 |
| `stddev_exec_time` | 耗时标准差 | 很大 → **参数敏感**：同一条 SQL 有时快有时慢 |

换算：`shared_blks_read` 块数 × 8KB ≈ 实际读盘量。

### 2. 单条查询层：`EXPLAIN (ANALYZE, BUFFERS)` 里看什么

| 看到什么 | 说明 | 常见原因 |
|---|---|---|
| `Seq Scan` 大表 + `Rows Removed by Filter` 很多 | 扫了很多行只要几行 | 缺索引 / 索引失效 |
| `Filter:` 里有函数或类型转换 | 索引列被包住 | 索引失效 |
| `rows` 估算值和 actual 差几个数量级 | 统计信息不准 | 需要 `ANALYZE` |
| `Nested Loop` 内层 `loops` 很大 | 内层被重复执行上万次 | 缺索引 / 驱动表选错 |
| `Sort Method: external merge  Disk` | 排序落盘 | `work_mem` 不足 |
| `Heap Fetches` 很高（Index Only Scan） | 索引可见性问题 | 表膨胀、需要 `VACUUM` |
| `Index Scan` 且扫描行数 ≈ 返回行数 | 已经很合理 | **无优化空间** |

### 3. 数据库层

| 看哪里 | 什么算异常 |
|---|---|
| `pg_stat_activity` 的 `wait_event` | 大量 `Lock` → 锁等待；`IO` → 磁盘瓶颈 |
| `pg_stat_user_tables.n_dead_tup` | 死元组很多、`last_autovacuum` 很久没跑 → 表膨胀 |
| 连接数 | 接近 `max_connections` → 应用没释放连接或用连接池不当 |
| `pg_locks` | 有长时间持有的锁 → 长事务 |

---

## 二、常见原因与对应措施

| # | 原因 | 典型迹象 | 措施 |
|---|---|---|---|
| 1 | 缺索引 | 大表 `Seq Scan`，过滤掉大部分行 | 建单列/复合索引；大表用 `CREATE INDEX CONCURRENTLY` |
| 2 | 索引失效：函数包列 | `WHERE date(created_at) = ...` | 改写成范围条件 `created_at >= ... AND < ...`，或建表达式索引 |
| 3 | 索引失效：隐式类型转换 | `varchar` 列与数字比较 | SQL 里显式转换，或统一类型 |
| 4 | 索引失效：`OR` / 前导 `%` / `!=` | `LIKE '%x'`、`a OR b` | 拆成 `UNION ALL`；全文索引；改写 |
| 5 | 复合索引顺序不对 | 有索引但没走 | 按「等值在前、范围在后」调整；最左前缀 |
| 6 | 统计信息过期 | 估算行数 vs 实际差几个数量级 | `ANALYZE`；必要时提高该列统计目标 |
| 7 | 写法问题 | `SELECT *`、大 `OFFSET` 分页、`IN (子查询)`、`UNION` 去重 | 只取需要的列；keyset 分页；`EXISTS`；`UNION ALL` |
| 8 | 参数敏感 | `stddev_exec_time` 大，有时快有时慢 | 分析参数分布；必要时 `plan_cache_mode` / 改写 |
| 9 | `work_mem` 不足 | 排序/哈希落盘 | 调大 `work_mem`（注意是每连接）或减少排序数据 |
| 10 | 表膨胀 | 死元组多、扫描块数远超有效数据 | `VACUUM`、调 autovacuum |
| 11 | 锁等待 / 长事务 | `wait_event = Lock` | 缩短事务、加合适索引减少锁范围 |
| 12 | 应用层 N+1 | 单条都不慢，但一天几十万次 | 批量查询、缓存、预聚合 |
| 13 | 架构层 | 高频统计类查询 | 物化视图、预聚合表、应用缓存 |

---

## 三、手动练习（3 天，在 `sample_target` 上做）

### Day 1：打开观察窗口

1. 让 `sample_target` 启用 `pg_stat_statements`：
   - `postgresql.conf` 加 `shared_preload_libraries = 'pg_stat_statements'`（需要重启）；
   - 在该库执行 `CREATE EXTENSION IF NOT EXISTS pg_stat_statements;`
2. 跑一批典型查询（简单、带过滤、带排序、带 JOIN、`LIKE`、函数包列）。
3. 看 top 10：

```sql
SELECT queryid, calls,
       round(mean_exec_time::numeric, 2) AS mean_ms,
       round(total_exec_time::numeric, 2) AS total_ms,
       rows, shared_blks_read, temp_blks_written,
       left(query, 100) AS q
FROM pg_stat_statements
ORDER BY total_exec_time DESC
LIMIT 10;
```

### Day 2：逐条诊断

对其中 5 条执行：

```sql
EXPLAIN (ANALYZE, BUFFERS) <你的 SQL>;
```

每条填一张卡片：

```
SQL：
耗时：
执行计划关键行：
我看到的迹象：
我的假设（原因编号 1–13）：
我打算怎么验证这个假设：
```

### Day 3：动手改 + 前后对比

挑 3 条真的改：

- 加索引 / 改写 SQL / `ANALYZE`；
- 同样的数据、同样的参数，改前改后各跑 5 次，记 P50、P95；
- 比对结果集是否完全一致。

---

## 四、这份练习的产出

1. **10 张诊断卡片** → 就是 agent 的「假设树」雏形；
2. **每个原因对应一个检查动作** → 就是 agent 的工具集；
3. **改前改后的数字** → 就是验证闭环的样本；
4. 哪些查询「无优化空间」→ agent 应该学会放弃的判断。

---

## 五、学习资源（按性价比排）

1. **PostgreSQL 官方文档 · Using EXPLAIN**：最权威，逐行解释计划节点。
2. **Use The Index, Luke**（use-the-index-luke.com）：索引设计和 SQL 写法的圣经，有中文翻译。
3. **pg_stat_statements 官方文档**：字段含义看一遍就够。
4. 德哥（digoal）的 PostgreSQL 博客：中文、实战向、偏深，按需查。
5. 《高性能 PostgreSQL》第三版：系统读，时间不够可跳读。
