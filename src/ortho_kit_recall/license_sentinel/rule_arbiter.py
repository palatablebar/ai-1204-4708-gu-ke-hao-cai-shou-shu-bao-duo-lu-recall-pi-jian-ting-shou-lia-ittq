"""多规则优先级仲裁器：保证相同规则集合在任意输入顺序下裁决一致。"""

from __future__ import annotations

from datetime import date
from typing import Iterable

from .contracts import DeviceLicenseRecord, LicenseVerdict, SuspensionRule

DEFAULT_RULE_PRIORITY: dict[str, int] = {
    "NATIONAL_RECALL": 100,
    "PROVINCIAL_SUSPEND": 80,
    "LICENSE_EXPIRED": 90,
    "LICENSE_SUSPENDED": 85,
    "HOSPITAL_HOLD": 60,
    "LOT_QUARANTINE": 50,
    "RESTRICTED_USE": 30,
    "ADVISORY_WATCH": 10,
    "CLEAR": 0,
}

ACTION_SEVERITY: dict[str, int] = {
    "BLOCK": 40,
    "BLOCK_LOT": 30,
    "RESTRICT": 20,
    "WARN": 10,
    "ALLOW": 0,
}


class LicenseRuleArbiter:
    """对同一耗材命中的多条停售/召回/限用规则执行顺序无关的优先级裁决。"""

    def __init__(self, priority_overrides: dict[str, int] | None = None) -> None:
        self._priorities = dict(DEFAULT_RULE_PRIORITY)
        if priority_overrides:
            for key, value in priority_overrides.items():
                self._priorities[str(key).upper()] = int(value)

    def effective_priority(self, rule: SuspensionRule) -> int:
        type_floor = self._priorities.get(rule.rule_type, 0)
        return max(rule.priority, type_floor)

    def _rule_sort_key(self, rule: SuspensionRule) -> tuple[int, int, str]:
        return (
            -self.effective_priority(rule),
            -ACTION_SEVERITY.get(rule.action, 0),
            rule.rule_id,
        )

    def _matches_kit_scope(
        self,
        rule: SuspensionRule,
        kit_id: str,
        license_record: DeviceLicenseRecord | None,
    ) -> bool:
        if not rule.active:
            return False
        if rule.scope_type == "KIT":
            return rule.target_id == kit_id
        if rule.scope_type == "LICENSE" and license_record is not None:
            return rule.target_id == license_record.license_id
        if rule.scope_type == "VENDOR" and license_record is not None:
            return rule.target_id == license_record.vendor_id
        if rule.scope_type == "ALL":
            return True
        return False

    def _synthetic_license_rules(
        self,
        kit_id: str,
        license_record: DeviceLicenseRecord | None,
        reference_date: str,
    ) -> list[SuspensionRule]:
        synthetic: list[SuspensionRule] = []
        if license_record is None:
            synthetic.append(
                SuspensionRule(
                    rule_id=f"SYS-MISSING-LIC-{kit_id}",
                    scope_type="KIT",
                    target_id=kit_id,
                    rule_type="LICENSE_SUSPENDED",
                    priority=95,
                    action="BLOCK",
                    reason="未检索到有效药监注册证，禁止放行",
                )
            )
            return synthetic

        if license_record.status.upper() != "ACTIVE":
            synthetic.append(
                SuspensionRule(
                    rule_id=f"SYS-LIC-STATUS-{license_record.license_id}",
                    scope_type="LICENSE",
                    target_id=license_record.license_id,
                    rule_type="LICENSE_SUSPENDED",
                    priority=self._priorities["LICENSE_SUSPENDED"],
                    action="BLOCK",
                    reason=f"注册证 {license_record.license_id} 当前状态为 {license_record.status}",
                )
            )

        ref_day = date.fromisoformat(reference_date)
        exp_day = date.fromisoformat(license_record.expiry_date)
        if exp_day < ref_day:
            synthetic.append(
                SuspensionRule(
                    rule_id=f"SYS-LIC-EXPIRED-{license_record.license_id}",
                    scope_type="LICENSE",
                    target_id=license_record.license_id,
                    rule_type="LICENSE_EXPIRED",
                    priority=self._priorities["LICENSE_EXPIRED"],
                    action="BLOCK",
                    reason=f"注册证 {license_record.license_id} 已于 {license_record.expiry_date} 失效",
                )
            )
        return synthetic

    def arbitrate(
        self,
        kit_id: str,
        license_record: DeviceLicenseRecord | None,
        rules: Iterable[SuspensionRule],
        reference_date: str,
        candidate_lot_ids: Iterable[str] = (),
    ) -> LicenseVerdict:
        lot_set = set(candidate_lot_ids)
        active_rules = list(rules)

        blocked_lots = sorted(
            {
                rule.target_id
                for rule in active_rules
                if rule.active
                and rule.scope_type == "LOT"
                and rule.action in {"BLOCK", "BLOCK_LOT"}
                and (not lot_set or rule.target_id in lot_set)
            }
        )

        matched: list[SuspensionRule] = [
            rule for rule in active_rules if self._matches_kit_scope(rule, kit_id, license_record)
        ]
        matched.extend(self._synthetic_license_rules(kit_id, license_record, reference_date))

        # 确定性排序：无论规则输入顺序如何，高优先级与高严厉度规则永远胜出
        ordered = sorted(matched, key=self._rule_sort_key)
        lic_id = license_record.license_id if license_record is not None else "UNREGISTERED"
        lic_ver = license_record.version if license_record is not None else 0

        if not ordered:
            return LicenseVerdict(
                kit_id=kit_id,
                license_id=lic_id,
                allowed=True,
                verdict_action="ALLOW",
                winning_rule_id=None,
                winning_priority=0,
                reason="注册证有效且无停售召回记录",
                matched_rule_ids=(),
                blocked_lot_ids=tuple(blocked_lots),
                license_version=lic_ver,
            )

        winner = ordered[0]
        allowed = winner.action != "BLOCK"
        return LicenseVerdict(
            kit_id=kit_id,
            license_id=lic_id,
            allowed=allowed,
            verdict_action=winner.action,
            winning_rule_id=winner.rule_id,
            winning_priority=self.effective_priority(winner),
            reason=winner.reason,
            matched_rule_ids=tuple(rule.rule_id for rule in ordered),
            blocked_lot_ids=tuple(blocked_lots),
            license_version=lic_ver,
        )
