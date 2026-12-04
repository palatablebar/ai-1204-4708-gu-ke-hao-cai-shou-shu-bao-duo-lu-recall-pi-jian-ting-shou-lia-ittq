"""主副厂商配额最大余额法（Hamilton Method）精确守恒分配引擎。"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from ortho_kit_recall.rank_harmonizer.contracts import RankedKitCandidate

from .contracts import KitAllocation


class LargestRemainderAllocator:
    """按最大余额法将需求总量无误差拆分至各主副厂商合规手术包。"""

    def __init__(self, default_vendor_weights: Mapping[str, float] | None = None) -> None:
        self._default_weights = {
            str(k): max(0.0, float(v)) for k, v in (default_vendor_weights or {}).items()
        }

    def allocate_integer_shares(
        self,
        total_units: int,
        weights: Mapping[str, float],
        capacities: Mapping[str, int] | None = None,
    ) -> dict[str, int]:
        """纯整数配额最大余额法分配，确保受容量约束下总和精确守恒。"""
        if total_units <= 0 or not weights:
            return {k: 0 for k in weights}

        positive_keys = [k for k, w in weights.items() if float(w) > 0.0]
        if not positive_keys:
            positive_keys = sorted(weights.keys())
            normalized_w = {k: 1.0 / len(positive_keys) for k in positive_keys}
        else:
            w_sum = sum(float(weights[k]) for k in positive_keys)
            normalized_w = {k: float(weights[k]) / w_sum for k in positive_keys}

        caps = {
            k: (int(capacities[k]) if capacities is not None and k in capacities else total_units)
            for k in weights
        }
        max_possible = sum(max(0, caps[k]) for k in positive_keys)
        target_total = min(int(total_units), max_possible)

        allocated: dict[str, int] = {k: 0 for k in weights}
        remaining = target_total
        active = [k for k in positive_keys if caps[k] > 0]

        while remaining > 0 and active:
            active_w_sum = sum(normalized_w[k] for k in active)
            if active_w_sum <= 0.0:
                shares = {k: remaining / len(active) for k in active}
            else:
                shares = {k: remaining * (normalized_w[k] / active_w_sum) for k in active}

            base_add: dict[str, int] = {}
            remainders: list[tuple[float, float, str]] = []
            progressed = 0
            for key in active:
                headroom = caps[key] - allocated[key]
                raw_share = shares[key]
                floor_val = min(headroom, int(math.floor(raw_share)))
                base_add[key] = floor_val
                allocated[key] += floor_val
                progressed += floor_val
                if allocated[key] < caps[key]:
                    rem = raw_share - math.floor(raw_share)
                    remainders.append((rem, normalized_w[key], key))

            remaining -= progressed
            if remaining <= 0:
                break

            remainders.sort(key=lambda item: (-item[0], -item[1], item[2]))
            distributed_this_round = 0
            for _, _, key in remainders:
                if remaining <= 0:
                    break
                if allocated[key] < caps[key]:
                    allocated[key] += 1
                    remaining -= 1
                    distributed_this_round += 1

            active = [k for k in active if allocated[k] < caps[k]]
            if progressed == 0 and distributed_this_round == 0:
                break

        return allocated

    def build_kit_allocations(
        self,
        candidates: Sequence[RankedKitCandidate],
        demand_qty: int,
        vendor_weights: Mapping[str, float] | None = None,
    ) -> tuple[tuple[KitAllocation, ...], int, bool]:
        if demand_qty <= 0 or not candidates:
            return (), 0, (demand_qty == 0)

        merged_weights = dict(self._default_weights)
        if vendor_weights:
            for vendor_id, weight in vendor_weights.items():
                merged_weights[str(vendor_id)] = max(0.0, float(weight))

        # 若同一厂商有多个候选包，按融合得分在该厂商内部细分权重
        vendor_groups: dict[str, list[RankedKitCandidate]] = {}
        for cand in candidates:
            vendor_groups.setdefault(cand.vendor_id, []).append(cand)

        kit_weights: dict[str, float] = {}
        kit_caps: dict[str, int] = {}
        for vendor_id, group in vendor_groups.items():
            v_weight = merged_weights.get(vendor_id, 1.0 / max(1, len(vendor_groups)))
            if v_weight <= 0.0:
                v_weight = 0.05
            score_sum = sum(max(1e-6, item.fused_score) for item in group)
            for item in group:
                kit_weights[item.kit_id] = v_weight * (max(1e-6, item.fused_score) / score_sum)
                kit_caps[item.kit_id] = max(0, item.available_qty)

        total_w = sum(kit_weights.values())
        norm_kit_weights = {
            k: (w / total_w if total_w > 0 else 1.0 / len(kit_weights))
            for k, w in kit_weights.items()
        }

        qty_map = self.allocate_integer_shares(demand_qty, norm_kit_weights, kit_caps)
        total_cap = sum(kit_caps.values())
        expected_total = min(int(demand_qty), total_cap)
        actual_total = sum(qty_map.values())
        conserved = actual_total == expected_total

        allocations: list[KitAllocation] = []
        for cand in candidates:
            w = norm_kit_weights[cand.kit_id]
            allocations.append(
                KitAllocation(
                    kit_id=cand.kit_id,
                    vendor_id=cand.vendor_id,
                    title=cand.title,
                    target_weight=w,
                    exact_quota=expected_total * w,
                    allocated_qty=qty_map[cand.kit_id],
                    available_qty=cand.available_qty,
                    calibrated_prob=cand.calibrated_prob,
                    fused_score=cand.fused_score,
                )
            )
        return tuple(allocations), actual_total, conserved
