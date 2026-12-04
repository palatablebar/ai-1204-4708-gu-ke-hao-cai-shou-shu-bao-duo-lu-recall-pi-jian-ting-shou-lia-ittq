"""M4 中心库房灭菌库存校验、隔离规格基线与两级规格裁决服务门面。"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from ortho_kit_recall.catalog_recall.contracts import KitDocument
from ortho_kit_recall.core.implant_ledger import ImplantLedger, LedgerDigest
from ortho_kit_recall.license_sentinel.contracts import LicenseVerdict
from ortho_kit_recall.procedure_tagger.contracts import TaggedProcedure

from .contracts import SpecBaselineKey, SpecZScoreSummary, SterileLotRecord, StockClearance
from .lot_validator import SterileLotValidator
from .spec_arbiter import HistoricalSpecSample, SpecAdjudicator, SpecBaselineRegistry
from .welford import WelfordRunningStats


class SterileStockService:
    """结合 SQLite 库存台账与资质裁决，执行灭菌效期过滤、隔离规格基线与两级规格裁决。"""

    def __init__(
        self,
        ledger: ImplantLedger,
        min_shelf_life_days: int = 14,
        max_spec_zscore: float = 3.2,
        spec_baseline_min_samples: int = 4,
        spec_soft_tolerance_mm: float = 2.0,
        spec_hard_tolerance_mm: float = 6.0,
        spec_rerank_penalty_weight: float = 0.18,
    ) -> None:
        self._ledger = ledger
        self.adjudicator = SpecAdjudicator(
            min_samples=spec_baseline_min_samples,
            soft_tolerance_mm=spec_soft_tolerance_mm,
            hard_tolerance_mm=spec_hard_tolerance_mm,
            max_spec_zscore=max_spec_zscore,
            rerank_penalty_weight=spec_rerank_penalty_weight,
        )
        self._validator = SterileLotValidator(
            min_shelf_life_days=min_shelf_life_days,
            max_spec_zscore=max_spec_zscore,
            spec_adjudicator=self.adjudicator,
        )

    def list_lots(self, kit_id: str | None = None) -> list[SterileLotRecord]:
        rows = self._ledger.list_sterile_lots(kit_id=kit_id)
        return [SterileLotRecord.from_dict(row) for row in rows]

    def update_lot_inventory(self, lot_id: str, available_qty: int, status: str = "AVAILABLE") -> LedgerDigest:
        return self._ledger.update_lot_stock(lot_id=lot_id, available_qty=available_qty, status=status.upper())

    def standardize_measurements(
        self,
        samples: Iterable[float],
        target_value: float,
    ) -> SpecZScoreSummary:
        """纯 Welford 标准化入口（保留 TRAP-32 数值稳健单测契约）。"""
        stats = WelfordRunningStats()
        stats.extend(samples)
        return stats.standardize(target_value, max_abs_z=self._validator.max_spec_zscore)

    def build_registry(
        self,
        historical_samples: Iterable[HistoricalSpecSample | Mapping[str, Any]] = (),
    ) -> SpecBaselineRegistry:
        registry = SpecBaselineRegistry(min_samples=self.adjudicator.min_samples)
        normalized: list[HistoricalSpecSample] = []
        for item in historical_samples:
            if isinstance(item, HistoricalSpecSample):
                normalized.append(item)
            else:
                normalized.append(
                    HistoricalSpecSample(
                        anatomy=str(item.get("anatomy", "unknown")),
                        procedure_family=str(item.get("procedure_family", "unknown")),
                        material=str(item.get("material", "unknown")),
                        measured_spec=float(item["measured_spec"]),
                    )
                )
        registry.register_historical(normalized)
        return registry

    def filter_candidates(
        self,
        verdicts: dict[str, LicenseVerdict],
        reference_date: str,
        tagged: TaggedProcedure | None = None,
        requested_spec_mm: float | None = None,
        historical_spec_samples: Iterable[float] = (),
        historical_structured_samples: Iterable[HistoricalSpecSample | Mapping[str, Any]] = (),
        kit_docs: Mapping[str, KitDocument] | None = None,
    ) -> dict[str, StockClearance]:
        lots_by_kit: dict[str, list[SterileLotRecord]] = {}
        for lot in self.list_lots():
            lots_by_kit.setdefault(lot.kit_id, []).append(lot)

        target_spec = requested_spec_mm
        if target_spec is None and tagged is not None:
            target_spec = tagged.requested_spec_mm

        # 历史样本按部位/品类桶隔离注册；纯数值旧样本归入当前术式桶。
        registry = self.build_registry(historical_structured_samples)
        legacy_samples = tuple(float(x) for x in historical_spec_samples)
        if legacy_samples and tagged is not None:
            registry.register_historical(
                HistoricalSpecSample(
                    anatomy=tagged.anatomy,
                    procedure_family=tagged.procedure_family,
                    material=(tagged.materials[0] if tagged.materials else "unknown"),
                    measured_spec=value,
                )
                for value in legacy_samples
            )

        docs = kit_docs or {}
        fallback_key = (
            SpecBaselineKey.from_doc(
                tagged.anatomy,
                tagged.procedure_family,
                tagged.materials[0] if tagged.materials else "unknown",
            )
            if tagged is not None
            else SpecBaselineKey.from_doc("unknown", "unknown", "unknown")
        )

        clearances: dict[str, StockClearance] = {}
        for kit_id, verdict in verdicts.items():
            kit_lots = lots_by_kit.get(kit_id, ())
            doc = docs.get(kit_id)
            if doc is not None:
                key = SpecBaselineKey.from_doc(doc.anatomy, doc.procedure_family, doc.material)
            else:
                key = fallback_key
            baseline = registry.build_baseline(key=key, lot_records=kit_lots)
            clearances[kit_id] = self._validator.evaluate_kit_stock(
                kit_id=kit_id,
                lots=kit_lots,
                verdict=verdict,
                reference_date=reference_date,
                requested_spec_mm=target_spec,
                baseline=baseline,
                baseline_key=key,
            )
        return clearances
