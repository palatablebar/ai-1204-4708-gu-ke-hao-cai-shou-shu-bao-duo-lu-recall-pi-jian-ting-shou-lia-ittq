"""M4 灭菌效期库存硬过滤与 Welford 规格归一化单元测试（含 TRAP-32）。"""

from __future__ import annotations

import math
import unittest

from ortho_kit_recall.core import ImplantLedger, default_data_dir, load_json_file
from ortho_kit_recall.license_sentinel import LicenseSentinelService
from ortho_kit_recall.sterile_stock import SterileStockService


class TestSterileStock(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = ImplantLedger(":memory:")
        catalog = load_json_file(default_data_dir() / "ortho_kit_catalog.json")
        suspensions = load_json_file(default_data_dir() / "suspension_orders.json")
        self.ledger.seed_from_catalog(catalog, suspensions)
        self.sentinel = LicenseSentinelService(self.ledger)
        self.service = SterileStockService(self.ledger, min_shelf_life_days=14, max_spec_zscore=3.2)

    def tearDown(self) -> None:
        self.ledger.close()

    def test_trap32_welford_handles_large_offset_without_catastrophic_cancellation(self) -> None:
        """TRAP-32: Welford 在线算法在大偏移量 1e9 下精确计算均值与方差，避免 E[x^2]-E[x]^2 灾难性相消。"""
        base = 1e9
        deltas = (-0.2, -0.1, 0.0, 0.1, 0.2)
        samples = [base + d for d in deltas]
        summary = self.service.standardize_measurements(samples, target_value=base + 0.1)

        self.assertFalse(summary.zero_variance)
        self.assertAlmostEqual(summary.mean, base, places=6)
        self.assertAlmostEqual(summary.variance, 0.02, places=6)
        self.assertAlmostEqual(summary.std, math.sqrt(0.02), places=6)
        self.assertAlmostEqual(summary.z_score, 0.1 / math.sqrt(0.02), places=5)
        self.assertTrue(summary.within_tolerance)

    def test_trap32_welford_zero_variance_protects_against_division_by_zero(self) -> None:
        """TRAP-32: 零方差批次返回 z_score=0.0 与 zero_variance=True，不触发 ZeroDivisionError 或 NaN。"""
        identical = [52.0, 52.0, 52.0, 52.0]
        summary = self.service.standardize_measurements(identical, target_value=52.5)
        self.assertTrue(summary.zero_variance)
        self.assertEqual(summary.variance, 0.0)
        self.assertEqual(summary.std, 0.0)
        self.assertEqual(summary.z_score, 0.0)
        self.assertFalse(math.isnan(summary.z_score))

    def test_filters_expired_sterile_lot_and_returns_ineligible(self) -> None:
        verdicts = self.sentinel.evaluate_batch(["KIT-KNEE-UNI-03"], reference_date="2026-06-15")
        clearances = self.service.filter_candidates(verdicts, reference_date="2026-06-15")
        clr = clearances["KIT-KNEE-UNI-03"]
        self.assertFalse(clr.eligible)
        self.assertEqual(clr.total_available_qty, 0)
        self.assertEqual(clr.rejection_code, "STERILE_EXPIRED")

    def test_excludes_quarantined_lot_while_retaining_healthy_lot(self) -> None:
        verdicts = self.sentinel.evaluate_batch(["KIT-HIP-TI-01"], reference_date="2026-06-15")
        clearances = self.service.filter_candidates(
            verdicts,
            reference_date="2026-06-15",
            requested_spec_mm=52.0,
        )
        clr = clearances["KIT-HIP-TI-01"]
        self.assertTrue(clr.eligible)
        self.assertEqual([lot.lot_id for lot in clr.eligible_lots], ["LOT-HIP01-A"])
        self.assertEqual(clr.total_available_qty, 12)
        self.assertEqual(len(clr.rejected_lots), 1)
        self.assertEqual(clr.rejected_lots[0].code, "LOT_QUARANTINED")

    def test_propagates_license_block_and_stock_update_bumps_digest(self) -> None:
        verdicts = self.sentinel.evaluate_batch(["KIT-ANKLE-FUS-01"], reference_date="2026-06-15")
        clearances = self.service.filter_candidates(verdicts, reference_date="2026-06-15")
        self.assertFalse(clearances["KIT-ANKLE-FUS-01"].eligible)
        self.assertEqual(clearances["KIT-ANKLE-FUS-01"].rejection_code, "LICENSE_BLOCKED")

        before = self.ledger.get_digest()
        after = self.service.update_lot_inventory("LOT-HIP01-A", available_qty=0, status="DEPLETED")
        self.assertGreater(after.stock_epoch, before.stock_epoch)
        self.assertNotEqual(after.stock_digest, before.stock_digest)


if __name__ == "__main__":
    unittest.main()
