"""M7 合规回执归档与对账服务门面。"""

from __future__ import annotations

import hashlib
from typing import Mapping, Sequence

from ortho_kit_recall.core.implant_ledger import ImplantLedger
from ortho_kit_recall.license_sentinel.contracts import LicenseVerdict
from ortho_kit_recall.quota_selector.contracts import QuotaPlan
from ortho_kit_recall.sterile_stock.contracts import StockClearance

from .contracts import AuditSummary, ComplianceReceipt, SafeRetrievalMetrics
from .ledger_auditor import ComplianceLedgerAuditor


class ComplianceLogService:
    """将手术室申请单的召回配额、拦截明细与安全评测指标写入 SQLite 审计台账。"""

    def __init__(self, ledger: ImplantLedger) -> None:
        self._ledger = ledger
        self._auditor = ComplianceLedgerAuditor()

    def evaluate_metrics_safely(
        self,
        retrieved_kit_ids: Sequence[str],
        relevant_kit_ids: Sequence[str],
        k: int = 3,
        pipeline_status: str = "OK",
    ) -> SafeRetrievalMetrics:
        return self._auditor.compute_safe_metrics(
            retrieved_kit_ids=retrieved_kit_ids,
            relevant_kit_ids=relevant_kit_ids,
            k=k,
            pipeline_status=pipeline_status,
        )

    def log_fulfillment(
        self,
        plan: QuotaPlan,
        verdicts: Mapping[str, LicenseVerdict],
        clearances: Mapping[str, StockClearance],
        relevant_kit_ids: Sequence[str] = (),
        top_k: int = 3,
    ) -> ComplianceReceipt:
        retrieved_ids = [item.kit_id for item in plan.allocations]
        metrics = self._auditor.compute_safe_metrics(
            retrieved_kit_ids=retrieved_ids,
            relevant_kit_ids=relevant_kit_ids,
            k=top_k,
            pipeline_status=plan.status_code,
        )
        blocked = self._auditor.collect_interceptions(verdicts=verdicts, clearances=clearances)
        selected = self._auditor.format_selected_kits(plan)
        spec_adjudications = self._auditor.collect_spec_adjudications(clearances)

        raw_id = f"{plan.requisition_id}:{plan.license_digest}:{plan.stock_digest}:{plan.cache_status}"
        receipt_id = "RCPT-" + hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:12].upper()

        receipt = ComplianceReceipt(
            receipt_id=receipt_id,
            requisition_id=plan.requisition_id,
            status_code=plan.status_code,
            license_digest=plan.license_digest,
            stock_digest=plan.stock_digest,
            cache_status=plan.cache_status,
            selected_kits=selected,
            blocked_kits=blocked,
            metrics=metrics,
            spec_adjudications=spec_adjudications,
            note=plan.note,
        )
        self._ledger.record_compliance_receipt(receipt.to_dict())
        return receipt

    def list_receipts(self, limit: int = 50) -> list[dict[str, object]]:
        return self._ledger.list_compliance_receipts(limit=limit)

    def reconcile_audit(self, limit: int = 200) -> AuditSummary:
        receipts = self._ledger.list_compliance_receipts(limit=limit)
        digest = self._ledger.get_digest()
        status_counts: dict[str, int] = {}
        cache_counts: dict[str, int] = {}
        interceptions = 0
        for row in receipts:
            st = str(row["status_code"])
            cs = str(row["cache_status"])
            status_counts[st] = status_counts.get(st, 0) + 1
            cache_counts[cs] = cache_counts.get(cs, 0) + 1
            interceptions += len(row.get("blocked_kits", []))
        return AuditSummary(
            total_receipts=len(receipts),
            status_breakdown=status_counts,
            cache_breakdown=cache_counts,
            total_interceptions=interceptions,
            active_license_digest=digest.license_digest,
            active_stock_digest=digest.stock_digest,
            invalidated_cache_entries=self._ledger.count_invalidated_cache_entries(),
        )
