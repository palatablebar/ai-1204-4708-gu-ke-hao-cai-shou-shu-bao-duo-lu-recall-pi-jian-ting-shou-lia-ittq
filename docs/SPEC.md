# 系统接口契约与持久化状态规范

## 1. 业务主链路

```text
手术室耗材申请单 (ProcedureRequisition)
  -> M1 procedure_tagger   : 解剖部位 / 材质 / 规格抽取与临床向量构造
  -> M2 catalog_recall     : Okapi BM25 倒排 + 8 维临床余弦向量双路召回
  -> M3 license_sentinel   : 药监注册证校验 + 多规则显式优先级仲裁 + 乐观锁版本管理
  -> M4 sterile_stock      : 灭菌效期 / 可用库存 / 批号隔离硬过滤 + Welford 规格归一化
  -> M5 rank_harmonizer    : RRF/分位数异构融合 + 温度缩放 ECE 校准 + OOD 拒识
  -> M6 quota_selector     : 主副厂商最大余额法配额守恒分配 + 策略摘要缓存失效重算
  -> M7 compliance_log     : 合规回执归档 + 停售拦截归因 + 防 0/0 安全评测对账
```

## 2. SQLite WAL 持久化模型

核心账本位于 `src/ortho_kit_recall/core/implant_ledger.py`，启用 `journal_mode=WAL`、`synchronous=NORMAL` 与 `foreign_keys=ON`，包含 6 张表：

| 表名 | 主键 | 用途与跨模块传播作用 |
| --- | --- | --- |
| `device_licenses` | `license_id` | 存储器械注册证状态、有效期与乐观锁 `version`；更新时校验 `WHERE license_id=? AND version=?` |
| `suspension_rules` | `rule_id` | 存储国家召回、省局停售、院内冻结、批号隔离、限用与警示规则及显式 `priority` |
| `sterile_lots` | `lot_id` | 存储消毒供应中心灭菌批号、有效期、可用数量、库区与实测规格尺寸 |
| `ledger_state` | `singleton_id` | 维护单调递增 `policy_epoch`、`stock_epoch` 及确定性 SHA-256 摘要 `license_digest`、`stock_digest` |
| `recall_cache` | `cache_key` | 缓存键为 `<fingerprint>:<license_digest>:<stock_digest>`；策略或库存变更时自动标记 `invalidated=1` |
| `compliance_receipts` | `receipt_id` | 持久化每笔手术室申请单的放行配额、停售拦截明细与安全评测指标 |

## 3. 显式业务状态码

| 状态码 | 产生阶段 | 含义 |
| --- | --- | --- |
| `OK` | M5 / M6 | 存在合规可用手术包，且配额总量满足精确守恒 |
| `OOD_REJECTED` | M5 | 非骨科术式、临床向量余弦过低或校准置信度与解剖重合度双低，触发显式拒识 |
| `ALL_SUSPENDED_EMPTY` | M5 | 全部候选手术包命中停售/召回令或注册证失效，无可放行耗材 |
| `ZERO_STOCK_EMPTY` | M5 | 全部候选手术包灭菌批号过期、近效期拦截、隔离、库存耗尽，或批号实测规格全部触发 `SPEC_HARD_REJECT` 硬公差门 |
| `EVALUATED` | M7 | 检索集合与相关集均非空，正常输出 P@K / R@K / F1 / MRR / NDCG@K |
| `EMPTY_RELEVANT_SET` | M7 | 相关标注集为空，所有指标安全返回 `0.0`，不发生 0/0 异常 |

## 4. HTTP API 路由

服务端基于标准库 `ThreadingHTTPServer` 实现（`src/ortho_kit_recall/server.py`），容器内端口 `8000`，Compose 映射宿主机 `18208:8000`：

- `GET /healthz`：返回服务状态、当前 `policy_epoch`、`license_digest`、`stock_digest` 及温度参数。
- `GET /routes`：返回已注册路由元数据列表。
- `GET /api/licenses`：返回全部注册证（含乐观锁版本号）与停售规则清单。
- `GET /api/audit?limit=30`：返回合规对账汇总与近期核验回执。
- `POST /api/recall`：接收申请单 JSON，执行完整 7 模块链路并返回配额与合规回执。
- `POST /api/suspensions`：发布新停售/召回规则，返回新 `license_digest` 与被作废的旧缓存数。
- `POST /api/licenses/update`：按 `expected_version` 执行乐观锁更新，版本冲突时返回 HTTP `409 Conflict`。

## 5. 策略配置

默认策略文件为 `configs/implant_policy.json`，涵盖 BM25 参数（`k1=1.5, b=0.75`）、RRF 与分位数权重（`rrf_k=60, 0.6/0.4`）、温度缩放搜索边界与校准参考样本、规则优先级表、灭菌最小剩余效期阈值（14 天）以及默认主副厂商配额比例。

## 6. 毫米规格两级裁决与隔离基线

- **隔离基线（TRAP-61）**：M4 以 `(anatomy, procedure_family, material)` 为桶键（`SpecBaselineKey`）维护 `SpecBaselineRegistry`。每个手术包的规格基线仅聚合同桶历史样本（`historical_structured_samples`）与同桶在册灭菌批号，不同部位/品类样本物理隔离，绝不混算均值/方差。旧版纯数值 `historical_spec_samples` 归入当前术式桶以保持兼容。
- **小样本保护（TRAP-62）**：桶内有效样本数低于 `spec_baseline_min_samples`（默认 4）或零方差时，基线标记 `reliable=false`/`small_sample=true`，不做 z-score 硬杀，避免误杀少见规格；软降级力度额外折半。
- **两级裁决**：
  - 硬门 `spec_hard_tolerance_mm`（默认 6mm）：绝对毫米偏差超限即在任意样本量下剔除批号（`SPEC_HARD_REJECT`），其库存容量不计入，防止大偏差批号挤占更合适的包；
  - 软门 `spec_soft_tolerance_mm`（默认 2mm）与可靠基线下的 `max_spec_zscore`：超限批号保留放行但标记 `SPEC_SOFT_PENALTY`，并产生 `rerank_penalty`（权重 `spec_rerank_penalty_weight`，默认 0.18）下调 M5 融合分改变精排序。
- **补录改判与旧配额失效（TRAP-63）**：历史样本（含结构化桶样本）纳入 `ProcedureRequisition.fingerprint()`。补录同类样本使指纹变化，`recall_cache` 不再命中并触发重算，同单旧配额自然失效。
- **回执依据**：M7 合规回执新增 `spec_adjudications` 字段，逐包记录桶键、基线样本数/均值/方差/可靠性、各批号 `RELEASE/SPEC_SOFT_PENALTY/SPEC_HARD_REJECT` 裁决、偏差毫米数与精排降级因子，并持久化至 `compliance_receipts.spec_adjudications_json`。
