"""M4 灭菌库存过滤与规格偏差归一化的数据契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class SpecBaselineKey:
    """规格基线分桶键：解剖部位 + 术式族 + 材质，确保不同部位/品类样本绝不混算。"""

    anatomy: str
    procedure_family: str
    material: str

    @classmethod
    def from_doc(cls, anatomy: str, procedure_family: str, material: str) -> "SpecBaselineKey":
        return cls(
            anatomy=str(anatomy or "unknown"),
            procedure_family=str(procedure_family or "unknown"),
            material=str(material or "unknown"),
        )

    @property
    def bucket_id(self) -> str:
        return f"{self.anatomy}|{self.procedure_family}|{self.material}"

    def to_dict(self) -> dict[str, str]:
        return {
            "anatomy": self.anatomy,
            "procedure_family": self.procedure_family,
            "material": self.material,
            "bucket_id": self.bucket_id,
        }


@dataclass(frozen=True)
class SpecBaseline:
    """单个部位/品类桶的规格基线（仅由同桶历史样本与同桶在册批号构成，跨桶物理隔离）。"""

    key: SpecBaselineKey
    historical_samples: tuple[float, ...]
    lot_samples: tuple[float, ...]
    sample_count: int
    mean: float
    variance: float
    std: float
    zero_variance: bool
    reliable: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "bucket": self.key.to_dict(),
            "historical_samples": list(self.historical_samples),
            "lot_samples": list(self.lot_samples),
            "sample_count": self.sample_count,
            "mean": round(self.mean, 6),
            "variance": round(self.variance, 8),
            "std": round(self.std, 6),
            "zero_variance": self.zero_variance,
            "reliable": self.reliable,
        }


@dataclass(frozen=True)
class LotSpecVerdict:
    """单个灭菌批号相对目标毫米规格的两级裁决结果。"""

    lot_id: str
    measured_spec: float
    target_spec: float
    abs_deviation_mm: float
    z_score: float
    decision: str  # RELEASE / SPEC_SOFT_PENALTY / SPEC_HARD_REJECT
    small_sample: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "measured_spec": self.measured_spec,
            "target_spec": self.target_spec,
            "abs_deviation_mm": round(self.abs_deviation_mm, 4),
            "z_score": round(self.z_score, 4),
            "decision": self.decision,
            "small_sample": self.small_sample,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class SpecAdjudication:
    """手术包级规格裁决：记录基线依据、批号放行明细与精排降级因子。"""

    kit_id: str
    target_spec_mm: float
    baseline: SpecBaseline
    small_sample: bool
    hard_rejected_lots: tuple[LotSpecVerdict, ...] = field(default_factory=tuple)
    soft_penalized_lots: tuple[LotSpecVerdict, ...] = field(default_factory=tuple)
    released_lots: tuple[LotSpecVerdict, ...] = field(default_factory=tuple)
    rerank_penalty: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "kit_id": self.kit_id,
            "target_spec_mm": self.target_spec_mm,
            "small_sample": self.small_sample,
            "rerank_penalty": round(self.rerank_penalty, 6),
            "baseline": self.baseline.to_dict(),
            "released_lots": [v.to_dict() for v in self.released_lots],
            "soft_penalized_lots": [v.to_dict() for v in self.soft_penalized_lots],
            "hard_rejected_lots": [v.to_dict() for v in self.hard_rejected_lots],
        }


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
    abs_deviation_mm: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "kit_id": self.kit_id,
            "code": self.code,
            "reason": self.reason,
            "abs_deviation_mm": round(self.abs_deviation_mm, 4) if self.abs_deviation_mm is not None else None,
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
    spec_adjudication: SpecAdjudication | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kit_id": self.kit_id,
            "eligible": self.eligible,
            "total_available_qty": self.total_available_qty,
            "eligible_lot_ids": [lot.lot_id for lot in self.eligible_lots],
            "rejected_lots": [rej.to_dict() for rej in self.rejected_lots],
            "spec_summary": self.spec_summary.to_dict(),
            "spec_adjudication": self.spec_adjudication.to_dict() if self.spec_adjudication else None,
            "rejection_code": self.rejection_code,
            "rejection_reason": self.rejection_reason,
        }
