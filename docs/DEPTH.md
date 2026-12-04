# 骨科耗材手术包多路召回与批件停售联动引擎 — 深度架构与陷阱登记

- 领域：AI/ML - 搜索与推荐
- 规模：精简
- 运行形态：CLI/API（纯 Python 3.11 标准库，无第三方依赖）
- 持久化：SQLite WAL 账本（注册证版本、停售规则、灭菌库存、策略摘要缓存、合规回执）

## 功能模块

| 编号 | 模块名称 | 职责说明 | 核心文件 | 独立测试 |
| --- | --- | --- | --- | --- |
| M1 | procedure_tagger | 骨科手术名称/解剖部位/内植物材质规格抽取与标准化标签及临床向量构造 | `src/ortho_kit_recall/procedure_tagger/__init__.py` `src/ortho_kit_recall/procedure_tagger/contracts.py` `src/ortho_kit_recall/procedure_tagger/anatomy_parser.py` `src/ortho_kit_recall/procedure_tagger/service.py` | `tests/test_procedure_tagger.py` |
| M2 | catalog_recall | 手术包目录 Okapi BM25 倒排索引与 8 维临床适配向量双路召回 | `src/ortho_kit_recall/catalog_recall/__init__.py` `src/ortho_kit_recall/catalog_recall/contracts.py` `src/ortho_kit_recall/catalog_recall/dual_retriever.py` `src/ortho_kit_recall/catalog_recall/service.py` | `tests/test_catalog_recall.py` |
| M3 | license_sentinel | 药监器械注册证乐观锁维护与停售/召回/限用多规则顺序无关优先级裁决 | `src/ortho_kit_recall/license_sentinel/__init__.py` `src/ortho_kit_recall/license_sentinel/contracts.py` `src/ortho_kit_recall/license_sentinel/rule_arbiter.py` `src/ortho_kit_recall/license_sentinel/service.py` | `tests/test_license_sentinel.py` |
| M4 | sterile_stock | 中心库房灭菌批号效期/隔离/库存硬过滤、按部位/品类隔离的规格基线与软/硬两级规格裁决、Welford 稳健归一化 | `src/ortho_kit_recall/sterile_stock/__init__.py` `src/ortho_kit_recall/sterile_stock/contracts.py` `src/ortho_kit_recall/sterile_stock/welford.py` `src/ortho_kit_recall/sterile_stock/spec_arbiter.py` `src/ortho_kit_recall/sterile_stock/lot_validator.py` `src/ortho_kit_recall/sterile_stock/service.py` | `tests/test_sterile_stock.py` `tests/test_spec_arbitration.py` |
| M5 | rank_harmonizer | 异构 BM25 与向量分数 RRF/分位数融合、温度缩放 ECE 校准与 OOD 拒识 | `src/ortho_kit_recall/rank_harmonizer/__init__.py` `src/ortho_kit_recall/rank_harmonizer/contracts.py` `src/ortho_kit_recall/rank_harmonizer/fusion_calibrator.py` `src/ortho_kit_recall/rank_harmonizer/service.py` | `tests/test_rank_harmonizer.py` |
| M6 | quota_selector | 主副厂商配额最大余额法精确守恒分配与停售令更新后陈旧召回缓存作废 | `src/ortho_kit_recall/quota_selector/__init__.py` `src/ortho_kit_recall/quota_selector/contracts.py` `src/ortho_kit_recall/quota_selector/quota_allocator.py` `src/ortho_kit_recall/quota_selector/service.py` | `tests/test_quota_selector.py` |
| M7 | compliance_log | 手术耗材资质核验归档、停售拦截归因与全停售/空相关集防除零安全对账 | `src/ortho_kit_recall/compliance_log/__init__.py` `src/ortho_kit_recall/compliance_log/contracts.py` `src/ortho_kit_recall/compliance_log/ledger_auditor.py` `src/ortho_kit_recall/compliance_log/service.py` | `tests/test_compliance_log.py` |

## 模块依赖拓扑（DAG）

- `M1 procedure_tagger` -> 无跨模块依赖
- `M2 catalog_recall` -> `M1.contracts`
- `M3 license_sentinel` -> `core.implant_ledger`
- `M4 sterile_stock` -> `core.implant_ledger`, `M3.contracts`
- `M5 rank_harmonizer` -> `M1.contracts`, `M2.contracts`, `M4.contracts`
- `M6 quota_selector` -> `core.implant_ledger`, `M3.service`, `M5.contracts`
- `M7 compliance_log` -> `core.implant_ledger`, `M3.contracts`, `M4.contracts`, `M6.contracts`

所有跨模块调用仅经 `__init__.py`、`contracts.py` 或 `service.py` 公开门面衔接，不存在环依赖或私有实现穿透。

## 陷阱登记

| 陷阱编号 | 工程风险描述 | 处理机制 | 处理位置 | 测试 |
| --- | --- | --- | --- | --- |
| TRAP-19 | 多条停售召回/院内冻结/限用/警示规则同时命中同一耗材，按输入顺序短路导致结果漂移 | 统一归并显式优先级与动作严厉度并按 `(-priority, -severity, rule_id)` 确定性仲裁，任意排列规则顺序裁决不变 | `src/ortho_kit_recall/license_sentinel/rule_arbiter.py` | `tests/test_license_sentinel.py::TestLicenseSentinel::test_trap19_multi_rule_priority_is_order_invariant` |
| TRAP-24 | 主副厂商供应配额按浮点比例四舍五入后总和偏离手术室实际申领总量 | 采用最大余额法（Hamilton Method）并在库存上限触发时迭代重分配溢出量，确保整数配额总和精确守恒 | `src/ortho_kit_recall/quota_selector/quota_allocator.py` | `tests/test_quota_selector.py::TestQuotaSelector::test_trap24_largest_remainder_exact_conservation_for_equal_thirds` |
| TRAP-26 | 药监注册证并发更新缺乏版本校验，陈旧请求覆盖较新的停售状态 | SQLite 事务内执行 `UPDATE ... WHERE license_id=? AND version=?` 原子乐观锁检查，版本不匹配即抛 `OptimisticLockConflictError` | `src/ortho_kit_recall/core/implant_ledger.py` `src/ortho_kit_recall/license_sentinel/service.py` | `tests/test_license_sentinel.py::TestLicenseSentinel::test_trap26_optimistic_lock_rejects_stale_license_update` |
| TRAP-32 | 规格尺寸均值方差计算在大偏移量下发生灾难性相消，且零方差批次触发除零或 NaN | 采用 Welford 在线算法递推更新均值与平方离差，方差低于 `1e-12` 时安全返回 `z_score=0.0` 与 `zero_variance=True` | `src/ortho_kit_recall/sterile_stock/lot_validator.py` | `tests/test_sterile_stock.py::TestSterileStock::test_trap32_welford_handles_large_offset_without_catastrophic_cancellation` |
| TRAP-43 | 全停售/零合规候选查询或相关集为空时，Precision/Recall/NDCG 评测发生 0/0 除零崩溃 | 显式区分 `ALL_SUSPENDED_EMPTY`、`ZERO_STOCK_EMPTY`、`OOD_REJECTED`、`EMPTY_RELEVANT_SET` 状态码并安全返回 `0.0` | `src/ortho_kit_recall/compliance_log/ledger_auditor.py` | `tests/test_compliance_log.py::TestComplianceLog::test_trap43_all_suspended_empty_retrieval_avoids_zero_division` |
| TRAP-44 | 未校准适配度概率过度自信且面对非骨科/未知术式仍强行输出高分推荐 | 拟合后处理温度缩放参数 `T` 显著降低 ECE 与 NLL，并结合域内词典、余弦阈值与校准概率触发 `OOD_REJECTED` 拒识 | `src/ortho_kit_recall/rank_harmonizer/fusion_calibrator.py` | `tests/test_rank_harmonizer.py::TestRankHarmonizer::test_trap44_temperature_scaling_strictly_lowers_ece_and_nll` |
| TRAP-50 | BM25 与临床向量余弦分数尺度和分布异构，直接线性加权会被大幅放大的通道劫持排序 | 基于排名的 RRF 与经验分位数融合仅依赖通道内相对序，将 BM25 放大 1000 倍不改变融合分与排序 | `src/ortho_kit_recall/rank_harmonizer/fusion_calibrator.py` | `tests/test_rank_harmonizer.py::TestRankHarmonizer::test_trap50_rrf_quantile_fusion_is_invariant_to_bm25_scale_amplification` |
| TRAP-54 | 发布新应急停售令或变更注册证版本后，旧召回缓存继续命中导致已停售耗材被错误推荐 | 缓存键绑定 SQLite 全局 `license_digest` 与 `stock_digest`，策略更新立即递增 `policy_epoch` 并作废陈旧缓存触发重算 | `src/ortho_kit_recall/quota_selector/service.py` `src/ortho_kit_recall/core/implant_ledger.py` | `tests/test_quota_selector.py::TestQuotaSelector::test_trap54_suspension_order_invalidates_stale_recall_cache_and_recomputes` |
| TRAP-61 | 不同解剖部位/品类（如髋部 52mm 与脊柱 6.5mm）历史规格样本混入同一均值方差，基线被跨品类量纲污染 | 以 `(anatomy, procedure_family, material)` 为桶键的 `SpecBaselineRegistry` 物理隔离，基线仅聚合同桶历史样本与同桶在册批号，跨桶永不混算 | `src/ortho_kit_recall/sterile_stock/spec_arbiter.py` | `tests/test_spec_arbitration.py::TestSpecBaselineIsolation::test_different_anatomy_category_samples_never_mix_baseline` |
| TRAP-62 | 小样本下用 z-score 硬杀少见规格误杀可放行批号；反之尺寸相差过大的批号照常入选挤占更合适的包 | 两级裁决：桶样本不足或零方差时标记 `small_sample` 只软降级不硬杀；绝对毫米 `hard_tolerance_mm` 硬门在任意样本量下生效剔除大偏差批号，`soft_tolerance_mm`/z 门仅下调精排分 | `src/ortho_kit_recall/sterile_stock/spec_arbiter.py` `src/ortho_kit_recall/sterile_stock/lot_validator.py` | `tests/test_spec_arbitration.py::TestTwoTierAdjudication` |
| TRAP-63 | 补录同类历史样本使规格基线由不可靠变可靠、裁决改判后，同一张申请单的旧配额仍被命中 | 历史样本（含结构化桶样本）纳入申请单 `fingerprint()`，补录即改变指纹使旧 `recall_cache` 不命中并重算，合规回执 `spec_adjudications` 落桶基线、批号两级裁决与精排降级依据 | `src/ortho_kit_recall/procedure_tagger/contracts.py` `src/ortho_kit_recall/compliance_log/service.py` | `tests/test_spec_end_to_end.py::TestBackfillReAdjudication::test_backfill_same_category_samples_invalidates_old_quota_and_re_adjudicates` |
