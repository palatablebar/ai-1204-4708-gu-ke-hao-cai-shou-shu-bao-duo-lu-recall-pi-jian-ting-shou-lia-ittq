"""M4/M5/M6 规格毫米偏差两级裁决、隔离基线与补录改判失效专项测试。"""

from __future__ import annotations

import unittest

from ortho_kit_recall.catalog_recall import KitDocument
from ortho_kit_recall.license_sentinel import LicenseVerdict
from ortho_kit_recall.sterile_stock import (
    HistoricalSpecSample,
    SpecAdjudicator,
    SpecBaselineKey,
    SpecBaselineRegistry,
    SterileLotRecord,
    SterileStockService,
)
from ortho_kit_recall.core import ImplantLedger


HIP_KEY = SpecBaselineKey.from_doc("hip", "arthroplasty", "titanium")
SPINE_KEY = SpecBaselineKey.from_doc("lumbar", "spinal_fixation", "titanium")


def _lot(lot_id: str, kit_id: str, spec: float, qty: int = 5) -> SterileLotRecord:
    return SterileLotRecord(
        lot_id=lot_id,
        kit_id=kit_id,
        sterile_expiry="2027-06-01",
        available_qty=qty,
        warehouse_zone="CSSD-X",
        measured_spec=spec,
    )


def _allow_verdict(kit_id: str) -> LicenseVerdict:
    return LicenseVerdict(
        kit_id=kit_id,
        license_id=f"LIC-{kit_id}",
        allowed=True,
        verdict_action="CLEAR",
        winning_rule_id=None,
        winning_priority=0,
        reason="资质正常",
        matched_rule_ids=(),
        blocked_lot_ids=(),
        license_version=1,
    )


class TestSpecBaselineIsolation(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = SpecBaselineRegistry(min_samples=4)
        self.registry.register_historical(
            [
                HistoricalSpecSample("hip", "arthroplasty", "titanium", 51.8),
                HistoricalSpecSample("hip", "arthroplasty", "titanium", 52.0),
                HistoricalSpecSample("hip", "arthroplasty", "titanium", 52.2),
                HistoricalSpecSample("hip", "arthroplasty", "titanium", 52.0),
                # 脊柱 6.5mm 样本落入另一桶，绝不可污染髋部基线
                HistoricalSpecSample("lumbar", "spinal_fixation", "titanium", 6.5),
                HistoricalSpecSample("lumbar", "spinal_fixation", "titanium", 6.6),
            ]
        )

    def test_different_anatomy_category_samples_never_mix_baseline(self) -> None:
        hip_baseline = self.registry.build_baseline(HIP_KEY, [_lot("L1", "KIT-HIP", 52.1)])
        spine_baseline = self.registry.build_baseline(SPINE_KEY, [_lot("L2", "KIT-SPINE", 6.5)])

        # 髋部均值只由 52mm 量级样本决定，不含任何 6.5mm 脊柱样本
        self.assertAlmostEqual(hip_baseline.mean, 52.02, places=4)
        self.assertTrue(all(51.0 < v < 53.0 for v in hip_baseline.historical_samples))
        self.assertTrue(hip_baseline.reliable)
        # 脊柱桶样本量 3（含 1 批号）低于阈值 4 -> 小样本不可靠
        self.assertFalse(spine_baseline.reliable)
        self.assertAlmostEqual(spine_baseline.mean, 6.533333, places=4)


class TestTwoTierAdjudication(unittest.TestCase):
    def setUp(self) -> None:
        # 可靠基线：4 个紧密历史样本 + 批号，样本量足够且非零方差
        self.registry = SpecBaselineRegistry(min_samples=4)
        self.registry.register_historical(
            HistoricalSpecSample("hip", "arthroplasty", "titanium", v)
            for v in (51.9, 52.0, 52.1, 52.0)
        )
        self.adjudicator = SpecAdjudicator(
            min_samples=4,
            soft_tolerance_mm=2.0,
            hard_tolerance_mm=6.0,
            max_spec_zscore=3.2,
            rerank_penalty_weight=0.18,
        )

    def test_hard_tolerance_rejects_oversized_lot_even_under_small_sample(self) -> None:
        """尺寸相差太大的批号即使基线不可靠也被硬门拦截，不得挤占合适包。"""
        weak_registry = SpecBaselineRegistry(min_samples=4)
        weak_baseline = weak_registry.build_baseline(HIP_KEY, [_lot("L-BIG", "KIT-HIP", 70.0)])
        self.assertFalse(weak_baseline.reliable)  # 小样本
        verdict = self.adjudicator.adjudicate_lot(_lot("L-BIG", "KIT-HIP", 70.0), 52.0, weak_baseline)
        self.assertEqual(verdict.decision, "SPEC_HARD_REJECT")
        self.assertTrue(verdict.small_sample)

    def test_small_sample_does_not_hard_kill_rare_but_plausible_spec(self) -> None:
        """小样本下少见但物理可接受规格不被 z-score 误杀，最多软降级。"""
        weak_registry = SpecBaselineRegistry(min_samples=4)
        # 仅 1 个批号 -> 零方差不可靠；目标 52，批号 54（偏差 2，未超硬门 6）
        weak_baseline = weak_registry.build_baseline(HIP_KEY, [_lot("L-RARE", "KIT-HIP", 54.0)])
        verdict = self.adjudicator.adjudicate_lot(_lot("L-RARE", "KIT-HIP", 54.0), 52.0, weak_baseline)
        self.assertNotEqual(verdict.decision, "SPEC_HARD_REJECT")
        self.assertTrue(verdict.small_sample)

    def test_soft_breach_penalizes_but_keeps_lot_releasable(self) -> None:
        baseline = self.registry.build_baseline(HIP_KEY, [_lot("L-SOFT", "KIT-HIP", 55.0)])
        self.assertTrue(baseline.reliable)
        verdict = self.adjudicator.adjudicate_lot(_lot("L-SOFT", "KIT-HIP", 55.0), 52.0, baseline)
        self.assertEqual(verdict.decision, "SPEC_SOFT_PENALTY")
        adjudication = self.adjudicator.adjudicate_kit(
            "KIT-HIP", 52.0, baseline, [_lot("L-SOFT", "KIT-HIP", 55.0)]
        )
        # 软降级批号仍在 released 中（保留容量），但产生正的精排惩罚
        self.assertEqual([v.lot_id for v in adjudication.released_lots], ["L-SOFT"])
        self.assertGreater(adjudication.rerank_penalty, 0.0)
        self.assertEqual(adjudication.hard_rejected_lots, ())

    def test_close_spec_releases_with_zero_penalty(self) -> None:
        baseline = self.registry.build_baseline(HIP_KEY, [_lot("L-OK", "KIT-HIP", 52.1)])
        adjudication = self.adjudicator.adjudicate_kit(
            "KIT-HIP", 52.0, baseline, [_lot("L-OK", "KIT-HIP", 52.1)]
        )
        self.assertEqual(adjudication.released_lots[0].decision, "RELEASE")
        self.assertEqual(adjudication.rerank_penalty, 0.0)


class TestStockServiceSpecGate(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = ImplantLedger(":memory:")
        self.service = SterileStockService(
            self.ledger,
            min_shelf_life_days=14,
            spec_baseline_min_samples=4,
            spec_soft_tolerance_mm=2.0,
            spec_hard_tolerance_mm=6.0,
        )
        self.docs = {
            "KIT-HIP": KitDocument(
                "KIT-HIP", "髋包", "hip", "arthroplasty", "titanium", "V-AKMED", "LIC", (), (1.0,)
            ),
        }

    def tearDown(self) -> None:
        self.ledger.close()

    def _seed_lots(self, specs: dict[str, float]) -> None:
        for lot_id, spec in specs.items():
            self.ledger.seed_from_catalog(
                {
                    "licenses": [],
                    "sterile_lots": [
                        {
                            "lot_id": lot_id,
                            "kit_id": "KIT-HIP",
                            "sterile_expiry": "2027-06-01",
                            "available_qty": 4,
                            "warehouse_zone": "CSSD-X",
                            "measured_spec": spec,
                            "status": "AVAILABLE",
                        }
                    ],
                },
                {"rules": []},
            )

    def test_hard_rejected_lot_removed_from_capacity_and_recorded(self) -> None:
        self._seed_lots({"L-FIT": 52.0, "L-OVERSIZED": 65.0})
        verdicts = {"KIT-HIP": _allow_verdict("KIT-HIP")}
        clearances = self.service.filter_candidates(
            verdicts=verdicts,
            reference_date="2026-06-15",
            requested_spec_mm=52.0,
            kit_docs=self.docs,
        )
        clr = clearances["KIT-HIP"]
        self.assertTrue(clr.eligible)
        self.assertEqual([lot.lot_id for lot in clr.eligible_lots], ["L-FIT"])
        self.assertEqual(clr.total_available_qty, 4)  # 硬杀批号容量不计入
        reject_codes = {r.code for r in clr.rejected_lots}
        self.assertIn("SPEC_HARD_REJECT", reject_codes)
        hard = clr.spec_adjudication.hard_rejected_lots
        self.assertEqual([v.lot_id for v in hard], ["L-OVERSIZED"])

    def test_all_lots_hard_rejected_yields_zero_stock_empty_with_spec_code(self) -> None:
        self._seed_lots({"L-OVERSIZED": 80.0})
        verdicts = {"KIT-HIP": _allow_verdict("KIT-HIP")}
        clearances = self.service.filter_candidates(
            verdicts=verdicts,
            reference_date="2026-06-15",
            requested_spec_mm=52.0,
            kit_docs=self.docs,
        )
        clr = clearances["KIT-HIP"]
        self.assertFalse(clr.eligible)
        self.assertEqual(clr.rejection_code, "SPEC_HARD_REJECT")


if __name__ == "__main__":
    unittest.main()
