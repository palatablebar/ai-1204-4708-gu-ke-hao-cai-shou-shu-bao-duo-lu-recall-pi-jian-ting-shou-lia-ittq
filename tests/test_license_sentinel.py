"""M3 药监注册证校验、停售多规则裁决与乐观锁模块单元测试（含 TRAP-19 / TRAP-26）。"""

from __future__ import annotations

import itertools
import unittest

from ortho_kit_recall.core import (
    ImplantLedger,
    OptimisticLockConflictError,
    default_data_dir,
    load_json_file,
)
from ortho_kit_recall.license_sentinel import LicenseSentinelService, SuspensionRule


class TestLicenseSentinel(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = ImplantLedger(":memory:")
        catalog = load_json_file(default_data_dir() / "ortho_kit_catalog.json")
        suspensions = load_json_file(default_data_dir() / "suspension_orders.json")
        self.ledger.seed_from_catalog(catalog, suspensions)
        self.service = LicenseSentinelService(self.ledger)

    def tearDown(self) -> None:
        self.ledger.close()

    def test_trap19_multi_rule_priority_is_order_invariant(self) -> None:
        """TRAP-19: 多条停售召回/限用/警示规则同时命中同一耗材，任意排列规则顺序裁决完全一致。"""
        rules = [
            SuspensionRule(
                rule_id="R-LOW-WARN",
                scope_type="KIT",
                target_id="KIT-HIP-TI-01",
                rule_type="ADVISORY_WATCH",
                priority=10,
                action="WARN",
                reason="一般使用警示",
            ),
            SuspensionRule(
                rule_id="R-MID-RESTRICT",
                scope_type="KIT",
                target_id="KIT-HIP-TI-01",
                rule_type="RESTRICTED_USE",
                priority=30,
                action="RESTRICT",
                reason="限高级职称使用",
            ),
            SuspensionRule(
                rule_id="R-HIGH-HOSP",
                scope_type="LICENSE",
                target_id="GXZZ-20233130812",
                rule_type="HOSPITAL_HOLD",
                priority=60,
                action="BLOCK",
                reason="院内临时冻结",
            ),
            SuspensionRule(
                rule_id="R-TOP-NAT",
                scope_type="KIT",
                target_id="KIT-HIP-TI-01",
                rule_type="NATIONAL_RECALL",
                priority=100,
                action="BLOCK",
                reason="国家药监局一级应急召回",
            ),
        ]
        baseline = self.service.evaluate_kit("KIT-HIP-TI-01", "2026-06-15", rules_override=rules)
        self.assertFalse(baseline.allowed)
        self.assertEqual(baseline.winning_rule_id, "R-TOP-NAT")
        self.assertEqual(baseline.winning_priority, 100)
        self.assertEqual(
            baseline.matched_rule_ids,
            ("R-TOP-NAT", "R-HIGH-HOSP", "R-MID-RESTRICT", "R-LOW-WARN"),
        )
        for perm in itertools.permutations(rules):
            verdict = self.service.evaluate_kit("KIT-HIP-TI-01", "2026-06-15", rules_override=perm)
            self.assertEqual(verdict, baseline)

    def test_trap26_optimistic_lock_rejects_stale_license_update(self) -> None:
        """TRAP-26: 注册证并发乐观锁更新拒绝陈旧版本号提交覆盖。"""
        before = self.service.get_license_for_kit("KIT-HIP-TI-01")
        self.assertIsNotNone(before)
        self.assertEqual(before.version, 1)

        updated, digest1 = self.service.update_license_status(
            license_id=before.license_id,
            expected_version=1,
            new_status="SUSPENDED",
        )
        self.assertEqual(updated.version, 2)
        self.assertEqual(updated.status, "SUSPENDED")

        with self.assertRaises(OptimisticLockConflictError) as ctx:
            self.service.update_license_status(
                license_id=before.license_id,
                expected_version=1,
                new_status="ACTIVE",
            )
        self.assertEqual(ctx.exception.expected_version, 1)
        self.assertEqual(ctx.exception.actual_version, 2)

        after_fail = self.service.get_license_for_kit("KIT-HIP-TI-01")
        self.assertEqual(after_fail.status, "SUSPENDED")
        self.assertEqual(after_fail.version, 2)
        self.assertEqual(self.service.current_digest().license_digest, digest1.license_digest)

    def test_expired_license_triggers_automatic_block(self) -> None:
        verdict = self.service.evaluate_kit("KIT-HIP-REV-03", reference_date="2028-01-01")
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.verdict_action, "BLOCK")
        self.assertIn("失效", verdict.reason)

    def test_lot_quarantine_rule_collects_blocked_lot_without_blocking_whole_kit(self) -> None:
        verdict = self.service.evaluate_kit(
            "KIT-HIP-TI-01",
            reference_date="2026-06-15",
            candidate_lot_ids=("LOT-HIP01-A", "LOT-HIP01-B"),
        )
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.blocked_lot_ids, ("LOT-HIP01-B",))

    def test_publish_suspension_order_advances_policy_epoch_and_blocks_kit(self) -> None:
        before_digest = self.service.current_digest()
        new_digest = self.service.publish_suspension_order(
            SuspensionRule(
                rule_id="RULE-PROV-KNEE-99",
                scope_type="KIT",
                target_id="KIT-KNEE-CR-02",
                rule_type="PROVINCIAL_SUSPEND",
                priority=80,
                action="BLOCK",
                reason="省药监局抽检不合格暂停销售",
            )
        )
        self.assertGreater(new_digest.policy_epoch, before_digest.policy_epoch)
        self.assertNotEqual(new_digest.license_digest, before_digest.license_digest)
        verdict = self.service.evaluate_kit("KIT-KNEE-CR-02", reference_date="2026-06-15")
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.winning_rule_id, "RULE-PROV-KNEE-99")


if __name__ == "__main__":
    unittest.main()
