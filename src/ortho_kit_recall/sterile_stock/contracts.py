"""M4 灭菌库存过滤与规格偏差归一化的数据契约。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SterileLotRecord:
    """消毒供应中心灭菌批号库存记录。"""

    lot_id: str
    kit_id: str
    sterile_expiry: str
    available_qty: int
    warehouse_zone: str
    measured_spec: float
    status: str = "AVAILABLE"

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SterileLotRecord":
        return cls(
            lot_id=str(payload["lot_id"]),
            kit_id=str(payload["kit_id"]),
            sterile_expiry=str(payload["sterile_expiry"]),
            available_qty=int(payload["available_qty"]),
            warehouse_zone=str(payload["warehouse_zone"]),
            measured_spec=float(payload["measured_spec"]),
            status=str(payload.get("status", "AVAILABLE")).upper(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "kit_id": self.kit_id,
            "sterile_expiry": self.sterile_expiry,
            "available_qty": self.available_qty,
            "warehouse_zone": self.warehouse_zone,
            "measured_spec": self.measured_spec,
            "status": self.status,
        }


@dataclass(frozen=True)
class LotRejection:
    """单批号被拦截原因明细。"""

    lot_id: str
    kit_id: str
    code: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "kit_id": self.kit_id,
            "code": self.code,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class SpecZScoreSummary:
    """基于 Welford 在线算法计算的规格偏差统计摘要。"""

    sample_count: int
    mean: float
    variance: float
    std: float
    z_score: float
    zero_variance: bool
    within_tolerance: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_count": self.sample_count,
            "mean": round(self.mean, 6),
            "variance": round(self.variance, 8),
            "std": round(self.std, 6),
            "z_score": round(self.z_score, 4),
            "zero_variance": self.zero_variance,
            "within_tolerance": self.within_tolerance,
        }


@dataclass(frozen=True)
class StockClearance:
    """单个手术包经资质与灭菌库存联合校验后的放行结果。"""

    kit_id: str
    eligible: bool
    total_available_qty: int
    eligible_lots: tuple[SterileLotRecord, ...]
    rejected_lots: tuple[LotRejection, ...]
    spec_summary: SpecZScoreSummary
    rejection_code: str | None
    rejection_reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kit_id": self.kit_id,
            "eligible": self.eligible,
            "total_available_qty": self.total_available_qty,
            "eligible_lot_ids": [lot.lot_id for lot in self.eligible_lots],
            "rejected_lots": [rej.to_dict() for rej in self.rejected_lots],
            "spec_summary": self.spec_summary.to_dict(),
            "rejection_code": self.rejection_code,
            "rejection_reason": self.rejection_reason,
        }
