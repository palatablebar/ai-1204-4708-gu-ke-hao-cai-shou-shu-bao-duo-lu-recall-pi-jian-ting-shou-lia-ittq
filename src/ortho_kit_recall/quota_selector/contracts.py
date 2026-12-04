"""M6 主副厂商配额分配与缓存状态的数据契约。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class KitAllocation:
    """单个手术包按最大余额法分得的精确台次配额。"""

    kit_id: str
    vendor_id: str
    title: str
    target_weight: float
    exact_quota: float
    allocated_qty: int
    available_qty: int
    calibrated_prob: float
    fused_score: float

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "KitAllocation":
        return cls(
            kit_id=str(payload["kit_id"]),
            vendor_id=str(payload["vendor_id"]),
            title=str(payload["title"]),
            target_weight=float(payload["target_weight"]),
            exact_quota=float(payload["exact_quota"]),
            allocated_qty=int(payload["allocated_qty"]),
            available_qty=int(payload["available_qty"]),
            calibrated_prob=float(payload["calibrated_prob"]),
            fused_score=float(payload["fused_score"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kit_id": self.kit_id,
            "vendor_id": self.vendor_id,
            "title": self.title,
            "target_weight": round(self.target_weight, 6),
            "exact_quota": round(self.exact_quota, 6),
            "allocated_qty": self.allocated_qty,
            "available_qty": self.available_qty,
            "calibrated_prob": round(self.calibrated_prob, 4),
            "fused_score": round(self.fused_score, 6),
        }


@dataclass(frozen=True)
class QuotaPlan:
    """最终履约配额方案（含缓存状态与策略版本摘要）。"""

    requisition_id: str
    status_code: str
    demand_qty: int
    allocated_total: int
    conserved_exact: bool
    cache_status: str
    invalidated_stale_count: int
    license_digest: str
    stock_digest: str
    allocations: tuple[KitAllocation, ...]
    note: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "QuotaPlan":
        return cls(
            requisition_id=str(payload["requisition_id"]),
            status_code=str(payload["status_code"]),
            demand_qty=int(payload["demand_qty"]),
            allocated_total=int(payload["allocated_total"]),
            conserved_exact=bool(payload["conserved_exact"]),
            cache_status=str(payload["cache_status"]),
            invalidated_stale_count=int(payload.get("invalidated_stale_count", 0)),
            license_digest=str(payload["license_digest"]),
            stock_digest=str(payload["stock_digest"]),
            allocations=tuple(KitAllocation.from_dict(item) for item in payload.get("allocations", [])),
            note=str(payload.get("note", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "requisition_id": self.requisition_id,
            "status_code": self.status_code,
            "demand_qty": self.demand_qty,
            "allocated_total": self.allocated_total,
            "conserved_exact": self.conserved_exact,
            "cache_status": self.cache_status,
            "invalidated_stale_count": self.invalidated_stale_count,
            "license_digest": self.license_digest,
            "stock_digest": self.stock_digest,
            "allocations": [item.to_dict() for item in self.allocations],
            "note": self.note,
        }
