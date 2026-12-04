"""M3 注册证校验与停售裁决的数据契约定义。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DeviceLicenseRecord:
    """药监局三类骨科植入物注册证台账记录。"""

    license_id: str
    kit_id: str
    vendor_id: str
    device_name: str
    status: str
    expiry_date: str
    version: int
    approved_anatomies: tuple[str, ...]
    updated_at: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "DeviceLicenseRecord":
        return cls(
            license_id=str(payload["license_id"]),
            kit_id=str(payload["kit_id"]),
            vendor_id=str(payload["vendor_id"]),
            device_name=str(payload["device_name"]),
            status=str(payload["status"]),
            expiry_date=str(payload["expiry_date"]),
            version=int(payload["version"]),
            approved_anatomies=tuple(str(a) for a in payload.get("approved_anatomies", [])),
            updated_at=str(payload.get("updated_at", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "license_id": self.license_id,
            "kit_id": self.kit_id,
            "vendor_id": self.vendor_id,
            "device_name": self.device_name,
            "status": self.status,
            "expiry_date": self.expiry_date,
            "version": self.version,
            "approved_anatomies": list(self.approved_anatomies),
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class SuspensionRule:
    """药监召回令、省局停售令、院内冻结与批号隔离规则。"""

    rule_id: str
    scope_type: str
    target_id: str
    rule_type: str
    priority: int
    action: str
    reason: str
    issued_at: str = ""
    active: bool = True

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SuspensionRule":
        return cls(
            rule_id=str(payload["rule_id"]),
            scope_type=str(payload["scope_type"]).upper(),
            target_id=str(payload["target_id"]),
            rule_type=str(payload["rule_type"]).upper(),
            priority=int(payload["priority"]),
            action=str(payload["action"]).upper(),
            reason=str(payload["reason"]),
            issued_at=str(payload.get("issued_at", "")),
            active=bool(payload.get("active", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "scope_type": self.scope_type,
            "target_id": self.target_id,
            "rule_type": self.rule_type,
            "priority": self.priority,
            "action": self.action,
            "reason": self.reason,
            "issued_at": self.issued_at,
            "active": self.active,
        }


@dataclass(frozen=True)
class LicenseVerdict:
    """单个手术包经注册证与多规则仲裁后的最终资质裁决结果。"""

    kit_id: str
    license_id: str
    allowed: bool
    verdict_action: str
    winning_rule_id: str | None
    winning_priority: int
    reason: str
    matched_rule_ids: tuple[str, ...]
    blocked_lot_ids: tuple[str, ...]
    license_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "kit_id": self.kit_id,
            "license_id": self.license_id,
            "allowed": self.allowed,
            "verdict_action": self.verdict_action,
            "winning_rule_id": self.winning_rule_id,
            "winning_priority": self.winning_priority,
            "reason": self.reason,
            "matched_rule_ids": list(self.matched_rule_ids),
            "blocked_lot_ids": list(self.blocked_lot_ids),
            "license_version": self.license_version,
        }
