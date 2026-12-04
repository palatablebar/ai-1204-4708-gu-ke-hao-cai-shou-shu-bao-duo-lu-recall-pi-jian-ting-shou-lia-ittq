"""合规对账引擎：拦截归因聚合与空命中/空相关集防除零评测指标计算。"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from ortho_kit_recall.license_sentinel.contracts import LicenseVerdict
from ortho_kit_recall.quota_selector.contracts import QuotaPlan
from ortho_kit_recall.sterile_stock.contracts import StockClearance

from .contracts import InterceptionRecord, SafeRetrievalMetrics


class ComplianceLedgerAuditor:
    """负责拦截原因结构化归因与全停售/空相关集安全指标计算。"""

    def compute_safe_metrics(
        self,
        retrieved_kit_ids: Sequence[str],
        relevant_kit_ids: Sequence[str],
        k: int,
        pipeline_status: str = "OK",
    ) -> SafeRetrievalMetrics:
        top_k = max(1, int(k))
        retrieved = list(dict.fromkeys(str(x) for x in retrieved_kit_ids))[:top_k]
        relevant_set = {str(x) for x in relevant_kit_ids if str(x).strip()}

        if not relevant_set and not retrieved:
            status = pipeline_status if pipeline_status != "OK" else "EMPTY_BOTH"
            return SafeRetrievalMetrics(
                evaluation_status=status,
                k=top_k,
                retrieved_count=0,
                relevant_count=0,
                hit_count=0,
                precision_at_k=0.0,
                recall_at_k=0.0,
                f1_at_k=0.0,
                mrr=0.0,
                ndcg_at_k=0.0,
            )

        if not relevant_set:
            status = "EMPTY_RELEVANT_SET" if pipeline_status == "OK" else pipeline_status
            return SafeRetrievalMetrics(
                evaluation_status=status,
                k=top_k,
                retrieved_count=len(retrieved),
                relevant_count=0,
                hit_count=0,
                precision_at_k=0.0,
                recall_at_k=0.0,
                f1_at_k=0.0,
                mrr=0.0,
                ndcg_at_k=0.0,
            )

        if not retrieved:
            status = pipeline_status if pipeline_status != "OK" else "EMPTY_RETRIEVAL"
            return SafeRetrievalMetrics(
                evaluation_status=status,
                k=top_k,
                retrieved_count=0,
                relevant_count=len(relevant_set),
                hit_count=0,
                precision_at_k=0.0,
                recall_at_k=0.0,
                f1_at_k=0.0,
                mrr=0.0,
                ndcg_at_k=0.0,
            )

        hits = 0
        mrr = 0.0
        dcg = 0.0
        for rank, kit_id in enumerate(retrieved, start=1):
            if kit_id in relevant_set:
                hits += 1
                if mrr == 0.0:
                    mrr = 1.0 / rank
                dcg += 1.0 / math.log2(rank + 1.0)

        ideal_hits = min(len(relevant_set), top_k)
        idcg = sum(1.0 / math.log2(rank + 1.0) for rank in range(1, ideal_hits + 1))

        precision = hits / len(retrieved)
        recall = hits / len(relevant_set)
        f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0.0 else 0.0
        ndcg = (dcg / idcg) if idcg > 0.0 else 0.0

        return SafeRetrievalMetrics(
            evaluation_status="EVALUATED",
            k=top_k,
            retrieved_count=len(retrieved),
            relevant_count=len(relevant_set),
            hit_count=hits,
            precision_at_k=precision,
            recall_at_k=recall,
            f1_at_k=f1,
            mrr=mrr,
            ndcg_at_k=ndcg,
        )

    def collect_interceptions(
        self,
        verdicts: Mapping[str, LicenseVerdict],
        clearances: Mapping[str, StockClearance],
    ) -> tuple[InterceptionRecord, ...]:
        records: list[InterceptionRecord] = []
        all_kit_ids = sorted(set(verdicts.keys()) | set(clearances.keys()))
        for kit_id in all_kit_ids:
            verdict = verdicts.get(kit_id)
            clearance = clearances.get(kit_id)
            if verdict is not None and not verdict.allowed:
                records.append(
                    InterceptionRecord(
                        kit_id=kit_id,
                        stage="license_sentinel",
                        code=verdict.verdict_action,
                        winning_rule_id=verdict.winning_rule_id,
                        priority=verdict.winning_priority,
                        reason=verdict.reason,
                    )
                )
                continue
            if clearance is not None and not clearance.eligible:
                records.append(
                    InterceptionRecord(
                        kit_id=kit_id,
                        stage="sterile_stock",
                        code=clearance.rejection_code or "STOCK_BLOCKED",
                        winning_rule_id=None,
                        priority=0,
                        reason=clearance.rejection_reason or "库存或灭菌效期未通过校验",
                    )
                )
        records.sort(key=lambda r: (-r.priority, r.stage, r.kit_id))
        return tuple(records)

    def format_selected_kits(self, plan: QuotaPlan) -> tuple[dict[str, object], ...]:
        return tuple(item.to_dict() for item in plan.allocations)

    def collect_spec_adjudications(
        self,
        clearances: Mapping[str, StockClearance],
    ) -> tuple[dict[str, object], ...]:
        """汇总各候选包的规格两级裁决依据，写入合规回执供追溯。"""
        records: list[dict[str, object]] = []
        for kit_id in sorted(clearances.keys()):
            adjudication = clearances[kit_id].spec_adjudication
            if adjudication is None:
                continue
            records.append(adjudication.to_dict())
        return tuple(records)
