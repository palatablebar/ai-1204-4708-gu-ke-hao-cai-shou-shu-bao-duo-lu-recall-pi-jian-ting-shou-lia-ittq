"""M6 配额分配与版本感知召回缓存服务门面。"""

from __future__ import annotations

from typing import Callable, Mapping

from ortho_kit_recall.core.implant_ledger import ImplantLedger
from ortho_kit_recall.license_sentinel.service import LicenseSentinelService
from ortho_kit_recall.rank_harmonizer.contracts import HarmonizedRanking

from .contracts import QuotaPlan
from .quota_allocator import LargestRemainderAllocator


class QuotaSelectorService:
    """结合 SQLite 策略摘要缓存与最大余额法，输出守恒配额并在停售变更后自动失效旧缓存。"""

    def __init__(
        self,
        ledger: ImplantLedger,
        license_sentinel: LicenseSentinelService,
        default_vendor_weights: Mapping[str, float] | None = None,
    ) -> None:
        self._ledger = ledger
        self._license_sentinel = license_sentinel
        self._allocator = LargestRemainderAllocator(default_vendor_weights=default_vendor_weights)

    def allocate_shares(
        self,
        total_units: int,
        weights: Mapping[str, float],
        capacities: Mapping[str, int] | None = None,
    ) -> dict[str, int]:
        return self._allocator.allocate_integer_shares(
            total_units=total_units,
            weights=weights,
            capacities=capacities,
        )

    def select_with_cache(
        self,
        requisition_id: str,
        requisition_fingerprint: str,
        demand_qty: int,
        vendor_weights: Mapping[str, float],
        ranking_supplier: Callable[[], HarmonizedRanking],
    ) -> tuple[QuotaPlan, HarmonizedRanking | None]:
        """按当前注册证与库存版本摘要查询缓存；策略更新后自动作废旧缓存并重算。"""
        digest = self._license_sentinel.current_digest()
        cached_payload, invalidated_now = self._ledger.get_recall_cache(
            requisition_fingerprint=requisition_fingerprint,
            license_digest=digest.license_digest,
            stock_digest=digest.stock_digest,
        )
        total_invalidated_for_fp = self._ledger.count_invalidated_cache_entries(requisition_fingerprint)

        if cached_payload is not None:
            cached_plan = QuotaPlan.from_dict(cached_payload)
            hit_plan = QuotaPlan(
                requisition_id=requisition_id,
                status_code=cached_plan.status_code,
                demand_qty=cached_plan.demand_qty,
                allocated_total=cached_plan.allocated_total,
                conserved_exact=cached_plan.conserved_exact,
                cache_status="HIT",
                invalidated_stale_count=invalidated_now,
                license_digest=digest.license_digest,
                stock_digest=digest.stock_digest,
                allocations=cached_plan.allocations,
                note=cached_plan.note,
            )
            return hit_plan, None

        ranking = ranking_supplier()
        cache_status = "INVALIDATED_RECOMPUTED" if (invalidated_now > 0 or total_invalidated_for_fp > 0) else "MISS"

        if ranking.status_code != "OK" or not ranking.ranked_kits:
            empty_plan = QuotaPlan(
                requisition_id=requisition_id,
                status_code=ranking.status_code,
                demand_qty=demand_qty,
                allocated_total=0,
                conserved_exact=True,
                cache_status=cache_status,
                invalidated_stale_count=max(invalidated_now, total_invalidated_for_fp),
                license_digest=digest.license_digest,
                stock_digest=digest.stock_digest,
                allocations=(),
                note=ranking.rejection_reason or "无合规候选可分配",
            )
            self._ledger.put_recall_cache(
                requisition_fingerprint=requisition_fingerprint,
                license_digest=digest.license_digest,
                stock_digest=digest.stock_digest,
                payload=empty_plan.to_dict(),
            )
            return empty_plan, ranking

        allocations, allocated_total, conserved = self._allocator.build_kit_allocations(
            candidates=ranking.ranked_kits,
            demand_qty=demand_qty,
            vendor_weights=vendor_weights,
        )
        note = (
            "满足全部申领数量"
            if allocated_total == demand_qty
            else f"中心库房可用库存不足，按最大可用量 {allocated_total}/{demand_qty} 精确分配"
        )
        plan = QuotaPlan(
            requisition_id=requisition_id,
            status_code="OK",
            demand_qty=demand_qty,
            allocated_total=allocated_total,
            conserved_exact=conserved,
            cache_status=cache_status,
            invalidated_stale_count=max(invalidated_now, total_invalidated_for_fp),
            license_digest=digest.license_digest,
            stock_digest=digest.stock_digest,
            allocations=allocations,
            note=note,
        )
        self._ledger.put_recall_cache(
            requisition_fingerprint=requisition_fingerprint,
            license_digest=digest.license_digest,
            stock_digest=digest.stock_digest,
            payload=plan.to_dict(),
        )
        return plan, ranking
