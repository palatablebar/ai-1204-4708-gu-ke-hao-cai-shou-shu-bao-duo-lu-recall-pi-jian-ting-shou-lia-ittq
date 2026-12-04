"""M5 异构多路融合与置信度校准服务门面。"""

from __future__ import annotations

from typing import Any, Sequence

from ortho_kit_recall.catalog_recall.contracts import RecallBundle
from ortho_kit_recall.procedure_tagger.contracts import TaggedProcedure
from ortho_kit_recall.sterile_stock.contracts import StockClearance

from .contracts import CalibrationReport, HarmonizedRanking
from .fusion_calibrator import ScaleInvariantFusionEngine, TemperatureCalibrator


class RankHarmonizerService:
    """封装 RRF/分位数融合、温度缩放校准拟合与 OOD 未知术式拒识。"""

    def __init__(self, policy_fusion: dict[str, Any] | None = None) -> None:
        cfg = policy_fusion or {}
        bounds = cfg.get("temperature_bounds", [0.25, 5.0])
        self._calibrator = TemperatureCalibrator(
            default_temperature=float(cfg.get("default_temperature", 1.65)),
            min_temp=float(bounds[0]),
            max_temp=float(bounds[1]),
            num_bins=int(cfg.get("calibration_bins", 5)),
        )
        self._engine = ScaleInvariantFusionEngine(
            rrf_k=int(cfg.get("rrf_k", 60)),
            rrf_weight=float(cfg.get("rrf_weight", 0.6)),
            quantile_weight=float(cfg.get("quantile_weight", 0.4)),
            ood_min_cosine=float(cfg.get("ood_min_cosine", 0.34)),
            ood_min_calibrated_prob=float(cfg.get("ood_min_calibrated_prob", 0.42)),
            ood_min_anatomy_overlap=float(cfg.get("ood_min_anatomy_overlap", 0.2)),
            calibrator=self._calibrator,
        )

    @property
    def temperature(self) -> float:
        return self._calibrator.temperature

    def fit_calibration(self, reference_pairs: Sequence[dict[str, Any]]) -> CalibrationReport:
        logits = [float(pair["raw_logit"]) for pair in reference_pairs]
        labels = [int(pair["label"]) for pair in reference_pairs]
        return self._calibrator.fit(logits, labels)

    def harmonize(
        self,
        tagged: TaggedProcedure,
        recall_bundle: RecallBundle,
        clearances: dict[str, StockClearance],
        top_k: int = 3,
    ) -> HarmonizedRanking:
        return self._engine.fuse_and_calibrate(
            tagged=tagged,
            recall_bundle=recall_bundle,
            clearances=clearances,
            top_k=top_k,
        )
