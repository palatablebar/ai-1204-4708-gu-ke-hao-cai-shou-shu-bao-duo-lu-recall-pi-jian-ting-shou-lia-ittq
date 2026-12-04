"""M3 注册证哨兵服务：持久化规则管理、乐观锁更新与批量资质裁决。"""

from __future__ import annotations

from typing import Iterable

from ortho_kit_recall.core.implant_ledger import ImplantLedger, LedgerDigest

from .contracts import DeviceLicenseRecord, LicenseVerdict, SuspensionRule
from .rule_arbiter import LicenseRuleArbiter


class LicenseSentinelService:
    """负责药监注册证乐观锁维护、应急停售令发布与手术包资质裁决。"""

    def __init__(
        self,
        ledger: ImplantLedger,
        priority_overrides: dict[str, int] | None = None,
    ) -> None:
        self._ledger = ledger
        self._arbiter = LicenseRuleArbiter(priority_overrides=priority_overrides)

    def current_digest(self) -> LedgerDigest:
        return self._ledger.get_digest()

    def list_licenses(self) -> list[DeviceLicenseRecord]:
        return [DeviceLicenseRecord.from_dict(row) for row in self._ledger.list_licenses()]

    def list_rules(self, active_only: bool = True) -> list[SuspensionRule]:
        return [SuspensionRule.from_dict(row) for row in self._ledger.list_suspension_rules(active_only)]

    def get_license_for_kit(self, kit_id: str) -> DeviceLicenseRecord | None:
        for rec in self.list_licenses():
            if rec.kit_id == kit_id:
                return rec
        return None

    def update_license_status(
        self,
        license_id: str,
        expected_version: int,
        new_status: str,
        new_expiry: str | None = None,
    ) -> tuple[DeviceLicenseRecord, LedgerDigest]:
        """带乐观锁校验更新器械注册证状态并推进全局策略版本。"""
        updated_row, digest = self._ledger.update_license_optimistic(
            license_id=license_id,
            expected_version=expected_version,
            new_status=new_status.upper(),
            new_expiry=new_expiry,
        )
        return DeviceLicenseRecord.from_dict(updated_row), digest

    def publish_suspension_order(self, rule: SuspensionRule) -> LedgerDigest:
        """发布新停售/召回/冻结规则并自动作废旧版本召回缓存。"""
        return self._ledger.upsert_suspension_rule(rule.to_dict())

    def evaluate_kit(
        self,
        kit_id: str,
        reference_date: str,
        candidate_lot_ids: Iterable[str] = (),
        rules_override: Iterable[SuspensionRule] | None = None,
    ) -> LicenseVerdict:
        license_rec = self.get_license_for_kit(kit_id)
        rules = list(rules_override) if rules_override is not None else self.list_rules(active_only=True)
        return self._arbiter.arbitrate(
            kit_id=kit_id,
            license_record=license_rec,
            rules=rules,
            reference_date=reference_date,
            candidate_lot_ids=candidate_lot_ids,
        )

    def evaluate_batch(
        self,
        kit_ids: Iterable[str],
        reference_date: str,
    ) -> dict[str, LicenseVerdict]:
        licenses_by_kit = {rec.kit_id: rec for rec in self.list_licenses()}
        rules = self.list_rules(active_only=True)
        lot_rows = self._ledger.list_sterile_lots()
        lots_by_kit: dict[str, list[str]] = {}
        for lot in lot_rows:
            lots_by_kit.setdefault(str(lot["kit_id"]), []).append(str(lot["lot_id"]))

        verdicts: dict[str, LicenseVerdict] = {}
        for kit_id in kit_ids:
            verdicts[kit_id] = self._arbiter.arbitrate(
                kit_id=kit_id,
                license_record=licenses_by_kit.get(kit_id),
                rules=rules,
                reference_date=reference_date,
                candidate_lot_ids=lots_by_kit.get(kit_id, ()),
            )
        return verdicts
