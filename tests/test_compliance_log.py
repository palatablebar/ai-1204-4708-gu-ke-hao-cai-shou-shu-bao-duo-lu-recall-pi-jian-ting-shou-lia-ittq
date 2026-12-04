"""M7 合规核验回执、停售归因与空命中安全指标单元测试（含 TRAP-43）。"""

from __future__ import annotations

import math
import unittest

from ortho_kit_recall.compliance_log import ComplianceLogService
from ortho_kit_recall.core import ImplantLedger
from ortho_kit_recall.license_sentinel import LicenseVerdict
from ortho_kit_recall.quota_selector import KitAllocation, QuotaPlan
from ortho_kit_recall.sterile_stock import SpecZScoreSummary, StockClearance


class TestComplianceLog(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = ImplantLedger(":memory:")
        self.service = ComplianceLogService(self.ledger)

    def tearDown(self) -> None:
        self.ledger.close()

    def test_trap43_all_suspended_empty_retrieval_avoids_zero_division(self) -> None:
        """TRAP-43: 全停售导致零合规候选时，安全指标不触发 0/0 崩溃并返回显式状态码。"""
        metrics = self.service.evaluate_metrics_safely(
            retrieved_kit_ids=[],
            relevant_kit_ids=["KIT-ANKLE-FUS-01"],
            k=3,
            pipeline_status="ALL_SUSPENDED_EMPTY",
        )
        self.assertEqual(metrics.evaluation_status, "ALL_SUSPENDED_EMPTY")
        self.assertEqual(metrics.retrieved_count, 0)
        self.assertEqual(metrics.precision_at_k, 0.0)
        self.assertEqual(metrics.recall_at_k, 0.0)
        self.assertEqual(metrics.f1_at_k, 0.0)
        self.assertEqual(metrics.ndcg_at_k, 0.0)
        self.assertFalse(math.isnan(metrics.precision_at_k))

    def test_trap43_empty_relevant_set_returns_explicit_status_without_crash(self) -> None:
        """TRAP-43: 标注相关集为空时避免 0/0 除零，返回 EMPTY_RELEVANT_SET。"""
        metrics = self.service.evaluate_metrics_safely(
            retrieved_kit_ids=["KIT-SHOULDER-ANC-01"],
            relevant_kit_ids=[],
            k=3,
            pipeline_status="OK",
        )
        self.assertEqual(metrics.evaluation_status, "EMPTY_RELEVANT_SET")
        self.assertEqual(metrics.relevant_count, 0)
        self.assertEqual(metrics.recall_at_k, 0.0)
        self.assertEqual(metrics.ndcg_at_k, 0.0)

    def test_trap43_both_empty_ood_rejection_is_safe(self) -> None:
        """TRAP-43: OOD 拒识且无相关集时返回 OOD_REJECTED 状态且所有指标为 0.0。"""
        metrics = self.service.evaluate_metrics_safely(
            retrieved_kit_ids=[],
            relevant_kit_ids=[],
            k=3,
            pipeline_status="OOD_REJECTED",
        )
        self.assertEqual(metrics.evaluation_status, "OOD_REJECTED")
        self.assertEqual(metrics.mrr, 0.0)

    def test_standard_retrieval_metrics_compute_precision_recall_mrr_ndcg(self) -> None:
        metrics = self.service.evaluate_metrics_safely(
            retrieved_kit_ids=["KIT-HIP-CER-02", "KIT-HIP-TI-01", "KIT-HIP-REV-03"],
            relevant_kit_ids=["KIT-HIP-TI-01", "KIT-HIP-CER-02"],
            k=3,
            pipeline_status="OK",
        )
        self.assertEqual(metrics.evaluation_status, "EVALUATED")
        self.assertAlmostEqual(metrics.precision_at_k, 2 / 3, places=4)
        self.assertAlmostEqual(metrics.recall_at_k, 1.0, places=4)
        self.assertAlmostEqual(metrics.mrr, 1.0, places=4)
        self.assertAlmostEqual(metrics.ndcg_at_k, 1.0, places=4)

    def test_logs_interceptions_and_reconciles_sqlite_audit_summary(self) -> None:
        plan = QuotaPlan(
            requisition_id="REQ-AUD-01",
            status_code="OK",
            demand_qty=3,
            allocated_total=3,
            conserved_exact=True,
            cache_status="MISS",
            invalidated_stale_count=0,
            license_digest="lic-d1",
            stock_digest="stk-d1",
            allocations=(
                KitAllocation("KIT-HIP-TI-01", "V-AKMED", "生物全髋包", 1.0, 3.0, 3, 10, 0.82, 0.91),
            ),
            note="正常放行",
        )
        verdicts = {
            "KIT-ANKLE-FUS-01": LicenseVerdict(
                "KIT-ANKLE-FUS-01",
                "GXZZ-20203130199",
                False,
                "BLOCK",
                "RULE-NAT-RECALL-ANKLE-02",
                100,
                "国家药监局一级应急召回",
                ("RULE-NAT-RECALL-ANKLE-02",),
                (),
                2,
            )
        }
        clearances = {
            "KIT-KNEE-UNI-03": StockClearance(
                "KIT-KNEE-UNI-03",
                False,
                0,
                (),
                (),
                SpecZScoreSummary(1, 52.0, 0.0, 0.0, 0.0, True, True),
                "STERILE_EXPIRED",
                "灭菌批号已过期",
            )
        }
        receipt = self.service.log_fulfillment(
            plan=plan,
            verdicts=verdicts,
            clearances=clearances,
            relevant_kit_ids=["KIT-HIP-TI-01"],
            top_k=3,
        )
        self.assertEqual(len(receipt.blocked_kits), 2)
        self.assertEqual(receipt.blocked_kits[0].stage, "license_sentinel")
        self.assertEqual(receipt.blocked_kits[0].winning_rule_id, "RULE-NAT-RECALL-ANKLE-02")

        summary = self.service.reconcile_audit()
        self.assertEqual(summary.total_receipts, 1)
        self.assertEqual(summary.total_interceptions, 2)
        self.assertEqual(summary.status_breakdown["OK"], 1)


if __name__ == "__main__":
    unittest.main()
