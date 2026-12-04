"""M5 异构融合与置信度校准的数据契约。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CalibrationReport:
    """温度缩放前后的期望校准误差（ECE）与负对数似然（NLL）对比。"""

    temperature: float
    raw_ece: float
    calibrated_ece: float
    raw_nll: float
    calibrated_nll: float
    sample_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "temperature": round(self.temperature, 4),
            "raw_ece": round(self.raw_ece, 6),
            "calibrated_ece": round(self.calibrated_ece, 6),
            "raw_nll": round(self.raw_nll, 6),
            "calibrated_nll": round(self.calibrated_nll, 6),
            "sample_count": self.sample_count,
        }


@dataclass(frozen=True)
class RankedKitCandidate:
    """经 RRF/分位数融合与温度缩放校准后的候选手术包。"""

    kit_id: str
    title: str
    vendor_id: str
    anatomy: str
    bm25_rank: int | None
    vector_rank: int | None
    bm25_raw: float
    vector_raw: float
    rrf_score: float
    quantile_score: float
    fused_score: float
    raw_fit_prob: float
    calibrated_prob: float
    available_qty: int
    spec_z_score: float
    spec_rerank_penalty: float = 0.0
    spec_small_sample: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "kit_id": self.kit_id,
            "title": self.title,
            "vendor_id": self.vendor_id,
            "anatomy": self.anatomy,
            "bm25_rank": self.bm25_rank,
            "vector_rank": self.vector_rank,
            "bm25_raw": round(self.bm25_raw, 4),
            "vector_raw": round(self.vector_raw, 4),
            "rrf_score": round(self.rrf_score, 6),
            "quantile_score": round(self.quantile_score, 6),
            "fused_score": round(self.fused_score, 6),
            "raw_fit_prob": round(self.raw_fit_prob, 4),
            "calibrated_prob": round(self.calibrated_prob, 4),
            "available_qty": self.available_qty,
            "spec_z_score": round(self.spec_z_score, 4),
            "spec_rerank_penalty": round(self.spec_rerank_penalty, 6),
            "spec_small_sample": self.spec_small_sample,
        }


@dataclass(frozen=True)
class HarmonizedRanking:
    """M5 输出的最终合规候选排序与 OOD 拒识状态。"""

    requisition_id: str
    status_code: str
    ood_rejected: bool
    rejection_reason: str | None
    temperature: float
    ranked_kits: tuple[RankedKitCandidate, ...]
    filtered_out_reasons: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "requisition_id": self.requisition_id,
            "status_code": self.status_code,
            "ood_rejected": self.ood_rejected,
            "rejection_reason": self.rejection_reason,
            "temperature": round(self.temperature, 4),
            "ranked_kits": [item.to_dict() for item in self.ranked_kits],
            "filtered_out_reasons": dict(self.filtered_out_reasons),
        }
