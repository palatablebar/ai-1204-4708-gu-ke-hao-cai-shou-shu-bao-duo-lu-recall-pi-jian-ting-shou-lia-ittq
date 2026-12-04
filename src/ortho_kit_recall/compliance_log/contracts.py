"""M7 合规回执、停售归因与安全评测指标的数据契约。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SafeRetrievalMetrics:
    """防 0/0 崩溃的召回评测指标与显式状态码。"""

    evaluation_status: str
    k: int
    retrieved_count: int
    relevant_count: int
    hit_count: int
    precision_at_k: float
    recall_at_k: float
    f1_at_k: float
    mrr: float
    ndcg_at_k: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "evaluation_status": self.evaluation_status,
            "k": self.k,
            "retrieved_count": self.retrieved_count,
            "relevant_count": self.relevant_count,
            "hit_count": self.hit_count,
            "precision_at_k": round(self.precision_at_k, 4),
            "recall_at_k": round(self.recall_at_k, 4),
            "f1_at_k": round(self.f1_at_k, 4),
            "mrr": round(self.mrr, 4),
            "ndcg_at_k": round(self.ndcg_at_k, 4),
        }


@dataclass(frozen=True)
class InterceptionRecord:
    """单条停售/注册证/灭菌效期拦截归因记录。"""

    kit_id: str
    stage: str
    code: str
    winning_rule_id: str | None
    priority: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kit_id": self.kit_id,
            "stage": self.stage,
            "code": self.code,
            "winning_rule_id": self.winning_rule_id,
            "priority": self.priority,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ComplianceReceipt:
    """手术室申请单的完整合规核验与对账回执。"""

    receipt_id: str
    requisition_id: str
    status_code: str
    license_digest: str
    stock_digest: str
    cache_status: str
    selected_kits: tuple[dict[str, Any], ...]
    blocked_kits: tuple[InterceptionRecord, ...]
    metrics: SafeRetrievalMetrics
    spec_adjudications: tuple[dict[str, Any], ...] = ()
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "requisition_id": self.requisition_id,
            "status_code": self.status_code,
            "license_digest": self.license_digest,
            "stock_digest": self.stock_digest,
            "cache_status": self.cache_status,
            "selected_kits": list(self.selected_kits),
            "blocked_kits": [item.to_dict() for item in self.blocked_kits],
            "spec_adjudications": list(self.spec_adjudications),
            "metrics": self.metrics.to_dict(),
            "note": self.note,
        }


@dataclass(frozen=True)
class AuditSummary:
    """台账对账统计汇总。"""

    total_receipts: int
    status_breakdown: dict[str, int]
    cache_breakdown: dict[str, int]
    total_interceptions: int
    active_license_digest: str
    active_stock_digest: str
    invalidated_cache_entries: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_receipts": self.total_receipts,
            "status_breakdown": dict(self.status_breakdown),
            "cache_breakdown": dict(self.cache_breakdown),
            "total_interceptions": self.total_interceptions,
            "active_license_digest": self.active_license_digest,
            "active_stock_digest": self.active_stock_digest,
            "invalidated_cache_entries": self.invalidated_cache_entries,
        }
