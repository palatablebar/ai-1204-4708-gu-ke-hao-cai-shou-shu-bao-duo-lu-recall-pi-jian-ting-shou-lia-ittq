"""M6 主副厂商最大余额法配额分配与版本感知召回缓存单元测试（含 TRAP-24 / TRAP-54）。"""

from __future__ import annotations

import unittest

from ortho_kit_recall.core import ImplantLedger, default_data_dir, load_json_file
from ortho_kit_recall.license_sentinel import LicenseSentinelService, SuspensionRule
from ortho_kit_recall.quota_selector import QuotaSelectorService
from ortho_kit_recall.rank_harmonizer import HarmonizedRanking, RankedKitCandidate


def _make_ranking(req_id: str, kit_ids: tuple[str, ...]) -> HarmonizedRanking:
    vendors = {"KIT-HIP-TI-01": "V-AKMED", "KIT-HIP-CER-02": "V-CHUNLI", "KIT-HIP-REV-03": "V-WEIGAO"}
    items = tuple(
        RankedKitCandidate(
            kit_id=kid,
            title=f"手术包 {kid}",
            vendor_id=vendors.get(kid, "V-WEIGAO"),
            anatomy="hip",
            bm25_rank=idx,
            vector_rank=idx,
            bm25_raw=6.0 - idx,
            vector_raw=0.95 - 0.05 * idx,
            rrf_score=0.9 - 0.1 * idx,
            quantile_score=1.0 - 0.2 * (idx - 1),
            fused_score=0.95 - 0.1 * idx,
            raw_fit_prob=0.88,
            calibrated_prob=0.78,
            available_qty=10,
            spec_z_score=0.1,
        )
        for idx, kid in enumerate(kit_ids, start=1)
    )
    return HarmonizedRanking(
        requisition_id=req_id,
        status_code="OK",
        ood_rejected=False,
        rejection_reason=None,
        temperature=1.5,
        ranked_kits=items,
        filtered_out_reasons={},
    )


class TestQuotaSelector(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = ImplantLedger(":memory:")
        catalog = load_json_file(default_data_dir() / "ortho_kit_catalog.json")
        suspensions = load_json_file(default_data_dir() / "suspension_orders.json")
        self.ledger.seed_from_catalog(catalog, suspensions)
        self.sentinel = LicenseSentinelService(self.ledger)
        self.service = QuotaSelectorService(self.ledger, self.sentinel)

    def tearDown(self) -> None:
        self.ledger.close()

    def test_trap24_largest_remainder_exact_conservation_for_equal_thirds(self) -> None:
        """TRAP-24: 主副三厂商均分 10 套需求，最大余额法保证舍入后总配额精确守恒等于 10。"""
        weights = {"V-AKMED": 1 / 3, "V-CHUNLI": 1 / 3, "V-WEIGAO": 1 / 3}
        result = self.service.allocate_shares(10, weights)
        self.assertEqual(sum(result.values()), 10)
        self.assertEqual(sorted(result.values()), [3, 3, 4])

    def test_trap24_largest_remainder_respects_inventory_caps_and_conserves_sum(self) -> None:
        """TRAP-24: 当主厂商库存不足上限时，溢出配额重分配给副厂商并维持总量精确守恒。"""
        weights = {"KIT-A": 0.7, "KIT-B": 0.2, "KIT-C": 0.1}
        caps = {"KIT-A": 4, "KIT-B": 10, "KIT-C": 10}
        result = self.service.allocate_shares(10, weights, capacities=caps)
        self.assertEqual(result["KIT-A"], 4)
        self.assertEqual(sum(result.values()), 10)
        self.assertGreater(result["KIT-B"], result["KIT-C"])

    def test_trap54_suspension_order_invalidates_stale_recall_cache_and_recomputes(self) -> None:
        """TRAP-54: 发布器械停售令后自动作废旧版本召回缓存并触发重算，不再返回已停售包。"""
        calls = {"count": 0}
        state = {"kits": ("KIT-HIP-TI-01", "KIT-HIP-CER-02")}

        def supplier() -> HarmonizedRanking:
            calls["count"] += 1
            return _make_ranking("REQ-CACHE", state["kits"])

        plan1, _ = self.service.select_with_cache(
            requisition_id="REQ-CACHE",
            requisition_fingerprint="fp-hip-001",
            demand_qty=5,
            vendor_weights={"V-AKMED": 0.6, "V-CHUNLI": 0.4},
            ranking_supplier=supplier,
        )
        self.assertEqual(plan1.cache_status, "MISS")
        self.assertEqual(calls["count"], 1)

        plan2, _ = self.service.select_with_cache(
            requisition_id="REQ-CACHE",
            requisition_fingerprint="fp-hip-001",
            demand_qty=5,
            vendor_weights={"V-AKMED": 0.6, "V-CHUNLI": 0.4},
            ranking_supplier=supplier,
        )
        self.assertEqual(plan2.cache_status, "HIT")
        self.assertEqual(calls["count"], 1)

        # 发布停售令推进 SQLite 策略摘要，模拟上游过滤掉 KIT-HIP-TI-01
        self.sentinel.publish_suspension_order(
            SuspensionRule(
                rule_id="RULE-CACHE-INV-01",
                scope_type="KIT",
                target_id="KIT-HIP-TI-01",
                rule_type="NATIONAL_RECALL",
                priority=100,
                action="BLOCK",
                reason="停售令触发缓存失效测试",
            )
        )
        state["kits"] = ("KIT-HIP-CER-02",)

        plan3, _ = self.service.select_with_cache(
            requisition_id="REQ-CACHE",
            requisition_fingerprint="fp-hip-001",
            demand_qty=5,
            vendor_weights={"V-AKMED": 0.6, "V-CHUNLI": 0.4},
            ranking_supplier=supplier,
        )
        self.assertEqual(plan3.cache_status, "INVALIDATED_RECOMPUTED")
        self.assertEqual(calls["count"], 2)
        self.assertNotEqual(plan3.license_digest, plan1.license_digest)
        self.assertEqual([a.kit_id for a in plan3.allocations], ["KIT-HIP-CER-02"])
        self.assertEqual(plan3.allocated_total, 5)
        self.assertTrue(plan3.conserved_exact)

    def test_license_version_update_also_invalidates_recall_cache(self) -> None:
        calls = {"count": 0}

        def supplier() -> HarmonizedRanking:
            calls["count"] += 1
            return _make_ranking("REQ-LIC-CACHE", ("KIT-HIP-CER-02",))

        self.service.select_with_cache("REQ-LIC-CACHE", "fp-lic-002", 3, {}, supplier)
        self.assertEqual(calls["count"], 1)

        self.sentinel.update_license_status("GXZZ-20233130812", expected_version=1, new_status="SUSPENDED")
        plan_after, _ = self.service.select_with_cache("REQ-LIC-CACHE", "fp-lic-002", 3, {}, supplier)
        self.assertEqual(calls["count"], 2)
        self.assertEqual(plan_after.cache_status, "INVALIDATED_RECOMPUTED")

    def test_handles_empty_ranking_gracefully_with_zero_allocated_total(self) -> None:
        empty_rank = HarmonizedRanking(
            requisition_id="REQ-EMPTY-Q",
            status_code="ALL_SUSPENDED_EMPTY",
            ood_rejected=False,
            rejection_reason="全停售无可用包",
            temperature=1.5,
            ranked_kits=(),
            filtered_out_reasons={"KIT-ANKLE-FUS-01": "停售"},
        )
        plan, _ = self.service.select_with_cache(
            requisition_id="REQ-EMPTY-Q",
            requisition_fingerprint="fp-empty-003",
            demand_qty=4,
            vendor_weights={},
            ranking_supplier=lambda: empty_rank,
        )
        self.assertEqual(plan.status_code, "ALL_SUSPENDED_EMPTY")
        self.assertEqual(plan.allocated_total, 0)
        self.assertEqual(plan.allocations, ())
        self.assertTrue(plan.conserved_exact)


if __name__ == "__main__":
    unittest.main()
