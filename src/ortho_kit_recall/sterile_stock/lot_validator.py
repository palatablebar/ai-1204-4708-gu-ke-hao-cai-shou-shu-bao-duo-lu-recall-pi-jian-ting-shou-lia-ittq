"""灭菌批号效期硬过滤与 Welford 在线数值稳健标准化引擎。"""

from __future__ import annotations

import math
from datetime import date
from typing import Iterable

from ortho_kit_recall.license_sentinel.contracts import LicenseVerdict

from .contracts import LotRejection, SpecZScoreSummary, SterileLotRecord, StockClearance


class WelfordRunningStats:
    """Welford 在线均值与方差累加器：规避大偏移量灾难性相消与零方差除零。"""

    def __init__(self) -> None:
        self.count: int = 0
        self.mean: float = 0.0
        self._m2: float = 0.0

    def update(self, value: float) -> None:
        x = float(value)
        if not math.isfinite(x):
            return
        self.count += 1
        delta = x - self.mean
        self.mean += delta / self.count
        delta2 = x - self.mean
        self._m2 += delta * delta2

    def extend(self, values: Iterable[float]) -> None:
        for val in values:
            self.update(val)

    @property
    def population_variance(self) -> float:
        if self.count < 2:
            return 0.0
        return max(0.0, self._m2 / self.count)

    @property
    def sample_variance(self) -> float:
        if self.count < 2:
            return 0.0
        return max(0.0, self._m2 / (self.count - 1))

    @property
    def std(self) -> float:
        return math.sqrt(self.population_variance)

    def standardize(self, target_value: float, max_abs_z: float = 3.2) -> SpecZScoreSummary:
        var = self.population_variance
        sigma = math.sqrt(var)
        if self.count == 0 or sigma <= 1e-12:
            return SpecZScoreSummary(
                sample_count=self.count,
                mean=self.mean,
                variance=0.0,
                std=0.0,
                z_score=0.0,
                zero_variance=True,
                within_tolerance=True,
            )
        z_val = (float(target_value) - self.mean) / sigma
        return SpecZScoreSummary(
            sample_count=self.count,
            mean=self.mean,
            variance=var,
            std=sigma,
            z_score=z_val,
            zero_variance=False,
            within_tolerance=abs(z_val) <= max_abs_z,
        )


class SterileLotValidator:
    """结合资质裁决、灭菌效期与可用库存量执行手术包放行过滤。"""

    def __init__(self, min_shelf_life_days: int = 14, max_spec_zscore: float = 3.2) -> None:
        self.min_shelf_life_days = max(0, int(min_shelf_life_days))
        self.max_spec_zscore = float(max_spec_zscore)

    def evaluate_kit_stock(
        self,
        kit_id: str,
        lots: Iterable[SterileLotRecord],
        verdict: LicenseVerdict,
        reference_date: str,
        requested_spec_mm: float | None = None,
        historical_spec_samples: Iterable[float] = (),
    ) -> StockClearance:
        lot_list = list(lots)
        ref_day = date.fromisoformat(reference_date)
        stats = WelfordRunningStats()
        stats.extend(historical_spec_samples)
        for lot in lot_list:
            stats.update(lot.measured_spec)

        target_spec = requested_spec_mm if requested_spec_mm is not None else stats.mean
        spec_summary = stats.standardize(target_spec, max_abs_z=self.max_spec_zscore)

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
            )

        blocked_lot_set = set(verdict.blocked_lot_ids)
        eligible_lots: list[SterileLotRecord] = []
        rejected_lots: list[LotRejection] = []

        for lot in lot_list:
            if lot.lot_id in blocked_lot_set:
                rejected_lots.append(
                    LotRejection(lot.lot_id, kit_id, "LOT_QUARANTINED", "灭菌批号命中隔离规则")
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
            top_code = rejected_lots[0].code if rejected_lots else "NO_STERILE_LOT"
            top_reason = rejected_lots[0].reason if rejected_lots else "中心库房无该手术包可用灭菌批号"
            return StockClearance(
                kit_id=kit_id,
                eligible=False,
                total_available_qty=0,
                eligible_lots=(),
                rejected_lots=tuple(rejected_lots),
                spec_summary=spec_summary,
                rejection_code=top_code,
                rejection_reason=top_reason,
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
        )
