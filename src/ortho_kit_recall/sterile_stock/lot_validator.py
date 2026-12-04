"""灭菌批号效期硬过滤、Welford 在线数值稳健标准化与规格两级裁决引擎。"""

from __future__ import annotations

import math
from datetime import date
from typing import Iterable

from ortho_kit_recall.license_sentinel.contracts import LicenseVerdict

from .contracts import (
    LotRejection,
    SpecAdjudication,
    SpecBaseline,
    SpecBaselineKey,
    SpecZScoreSummary,
    SterileLotRecord,
    StockClearance,
)
from .spec_arbiter import SpecAdjudicator
from .welford import WelfordRunningStats


class SterileLotValidator:
    """结合资质裁决、灭菌效期、可用库存与规格两级裁决执行手术包放行过滤。"""

    def __init__(
        self,
        min_shelf_life_days: int = 14,
        max_spec_zscore: float = 3.2,
        spec_adjudicator: SpecAdjudicator | None = None,
    ) -> None:
        self.min_shelf_life_days = max(0, int(min_shelf_life_days))
        self.max_spec_zscore = float(max_spec_zscore)
        self.spec_adjudicator = spec_adjudicator or SpecAdjudicator(max_spec_zscore=max_spec_zscore)

    def evaluate_kit_stock(
        self,
        kit_id: str,
        lots: Iterable[SterileLotRecord],
        verdict: LicenseVerdict,
        reference_date: str,
        requested_spec_mm: float | None = None,
        baseline: SpecBaseline | None = None,
        baseline_key: SpecBaselineKey | None = None,
    ) -> StockClearance:
        lot_list = list(lots)
        ref_day = date.fromisoformat(reference_date)

        # 兼容旧入口：未提供隔离基线时，仅以本 kit 批号构建独立统计（绝不跨 kit 混算）。
        if baseline is None:
            fallback_key = baseline_key or SpecBaselineKey.from_doc("unknown", "unknown", "unknown")
            stats = WelfordRunningStats()
            stats.extend(lot.measured_spec for lot in lot_list)
            variance = stats.population_variance
            std = stats.std
            baseline = SpecBaseline(
                key=fallback_key,
                historical_samples=(),
                lot_samples=tuple(lot.measured_spec for lot in lot_list),
                sample_count=stats.count,
                mean=stats.mean,
                variance=variance,
                std=std,
                zero_variance=stats.count == 0 or std <= 1e-12,
                reliable=False,
            )

        target_spec = requested_spec_mm if requested_spec_mm is not None else baseline.mean
        spec_summary = self._summarize_target(baseline, target_spec)

        # 资质硬拦截优先，仍附带规格基线统计供回执追溯。
        if not verdict.allowed:
            rejected = tuple(
                LotRejection(
                    lot_id=lot.lot_id,
                    kit_id=kit_id,
                    code="LICENSE_BLOCKED",
                    reason=verdict.reason,
                )
                for lot in lot_list
            )
            return StockClearance(
                kit_id=kit_id,
                eligible=False,
                total_available_qty=0,
                eligible_lots=(),
                rejected_lots=rejected,
                spec_summary=spec_summary,
                rejection_code="LICENSE_BLOCKED",
                rejection_reason=verdict.reason,
                spec_adjudication=None,
            )

        blocked_lot_set = set(verdict.blocked_lot_ids)
        hard_spec_reject: dict[str, float] = {}
        spec_adjudication: SpecAdjudication | None = None
        if requested_spec_mm is not None and math.isfinite(float(requested_spec_mm)):
            spec_adjudication = self.spec_adjudicator.adjudicate_kit(
                kit_id=kit_id,
                target_spec=float(requested_spec_mm),
                baseline=baseline,
                lot_records=lot_list,
            )
            hard_spec_reject = {
                v.lot_id: v.abs_deviation_mm for v in spec_adjudication.hard_rejected_lots
            }

        eligible_lots: list[SterileLotRecord] = []
        rejected_lots: list[LotRejection] = []

        for lot in lot_list:
            if lot.lot_id in blocked_lot_set:
                rejected_lots.append(
                    LotRejection(lot.lot_id, kit_id, "LOT_QUARANTINED", "灭菌批号命中隔离规则")
                )
                continue
            if lot.lot_id in hard_spec_reject:
                deviation = hard_spec_reject[lot.lot_id]
                rejected_lots.append(
                    LotRejection(
                        lot.lot_id,
                        kit_id,
                        "SPEC_HARD_REJECT",
                        (
                            f"实测规格 {lot.measured_spec:g}mm 与目标 {requested_spec_mm:g}mm 偏差 "
                            f"{deviation:g}mm 超过硬公差 {self.spec_adjudicator.hard_tolerance_mm:g}mm"
                        ),
                        abs_deviation_mm=deviation,
                    )
                )
                continue
            if lot.status != "AVAILABLE":
                rejected_lots.append(
                    LotRejection(lot.lot_id, kit_id, "LOT_STATUS_HOLD", f"批号状态为 {lot.status}")
                )
                continue
            if lot.available_qty <= 0:
                rejected_lots.append(
                    LotRejection(lot.lot_id, kit_id, "ZERO_STOCK", "可用库存为 0")
                )
                continue
            expiry_day = date.fromisoformat(lot.sterile_expiry)
            days_left = (expiry_day - ref_day).days
            if days_left < 0:
                rejected_lots.append(
                    LotRejection(
                        lot.lot_id,
                        kit_id,
                        "STERILE_EXPIRED",
                        f"灭菌批号已于 {lot.sterile_expiry} 过期",
                    )
                )
                continue
            if days_left < self.min_shelf_life_days:
                rejected_lots.append(
                    LotRejection(
                        lot.lot_id,
                        kit_id,
                        "NEAR_EXPIRY_BLOCK",
                        f"灭菌剩余效期仅 {days_left} 天，低于阈值 {self.min_shelf_life_days} 天",
                    )
                )
                continue
            eligible_lots.append(lot)

        eligible_lots.sort(key=lambda item: (item.sterile_expiry, -item.available_qty, item.lot_id))
        total_qty = sum(lot.available_qty for lot in eligible_lots)
        if total_qty <= 0:
            top_code, top_reason = self._leading_rejection(rejected_lots)
            return StockClearance(
                kit_id=kit_id,
                eligible=False,
                total_available_qty=0,
                eligible_lots=(),
                rejected_lots=tuple(rejected_lots),
                spec_summary=spec_summary,
                rejection_code=top_code,
                rejection_reason=top_reason,
                spec_adjudication=spec_adjudication,
            )

        return StockClearance(
            kit_id=kit_id,
            eligible=True,
            total_available_qty=total_qty,
            eligible_lots=tuple(eligible_lots),
            rejected_lots=tuple(rejected_lots),
            spec_summary=spec_summary,
            rejection_code=None,
            rejection_reason=None,
            spec_adjudication=spec_adjudication,
        )

    def _summarize_target(self, baseline: SpecBaseline, target_spec: float) -> SpecZScoreSummary:
        """沿用 Welford 口径输出规格偏差摘要，保持 TRAP-32 数值稳健契约。"""
        if baseline.sample_count == 0 or baseline.std <= 1e-12:
            return SpecZScoreSummary(
                sample_count=baseline.sample_count,
                mean=baseline.mean,
                variance=baseline.variance,
                std=0.0,
                z_score=0.0,
                zero_variance=True,
                within_tolerance=True,
            )
        z_val = (float(target_spec) - baseline.mean) / baseline.std
        return SpecZScoreSummary(
            sample_count=baseline.sample_count,
            mean=baseline.mean,
            variance=baseline.variance,
            std=baseline.std,
            z_score=z_val,
            zero_variance=False,
            within_tolerance=abs(z_val) <= self.max_spec_zscore,
        )

    @staticmethod
    def _leading_rejection(rejected_lots: list[LotRejection]) -> tuple[str, str]:
        if not rejected_lots:
            return "NO_STERILE_LOT", "中心库房无该手术包可用灭菌批号"
        # 规格硬杀优先作为空结果主因，其次按出现顺序。
        for rej in rejected_lots:
            if rej.code == "SPEC_HARD_REJECT":
                return rej.code, rej.reason
        return rejected_lots[0].code, rejected_lots[0].reason
