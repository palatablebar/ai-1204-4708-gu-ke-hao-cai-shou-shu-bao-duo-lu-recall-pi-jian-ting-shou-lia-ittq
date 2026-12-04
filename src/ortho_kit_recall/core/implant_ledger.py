"""SQLite WAL 持久化台账：承载器械注册证、停售令、灭菌批号、召回缓存与合规回执。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class OptimisticLockConflictError(RuntimeError):
    """注册证或停售状态乐观锁版本冲突异常。"""

    def __init__(self, license_id: str, expected_version: int, actual_version: int | None) -> None:
        self.license_id = license_id
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"注册证 {license_id} 乐观锁冲突：期望版本 v{expected_version}，当前版本 {actual_version}"
        )


@dataclass(frozen=True)
class LedgerDigest:
    policy_epoch: int
    stock_epoch: int
    license_digest: str
    stock_digest: str
    updated_at: str

    def combined_key(self) -> str:
        return f"p{self.policy_epoch}:{self.license_digest}|s{self.stock_epoch}:{self.stock_digest}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def default_data_dir() -> Path:
    return default_project_root() / "sample_data"


def default_policy_path() -> Path:
    return default_project_root() / "configs" / "implant_policy.json"


def load_json_file(path: Path | str) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


class ImplantLedger:
    """基于 SQLite WAL 的骨科耗材监管与库存版本传播账本。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(db_path),
            timeout=15.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _init_schema(self) -> None:
        with self.transaction() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS device_licenses (
                    license_id TEXT PRIMARY KEY,
                    kit_id TEXT NOT NULL,
                    vendor_id TEXT NOT NULL,
                    device_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    expiry_date TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    approved_anatomies_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS suspension_rules (
                    rule_id TEXT PRIMARY KEY,
                    scope_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    rule_type TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    issued_at TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS sterile_lots (
                    lot_id TEXT PRIMARY KEY,
                    kit_id TEXT NOT NULL,
                    sterile_expiry TEXT NOT NULL,
                    available_qty INTEGER NOT NULL,
                    warehouse_zone TEXT NOT NULL,
                    measured_spec REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'AVAILABLE'
                );

                CREATE TABLE IF NOT EXISTS ledger_state (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    policy_epoch INTEGER NOT NULL DEFAULT 1,
                    stock_epoch INTEGER NOT NULL DEFAULT 1,
                    license_digest TEXT NOT NULL,
                    stock_digest TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS recall_cache (
                    cache_key TEXT PRIMARY KEY,
                    requisition_fingerprint TEXT NOT NULL,
                    license_digest TEXT NOT NULL,
                    stock_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    invalidated INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS compliance_receipts (
                    receipt_id TEXT PRIMARY KEY,
                    requisition_id TEXT NOT NULL,
                    status_code TEXT NOT NULL,
                    license_digest TEXT NOT NULL,
                    stock_digest TEXT NOT NULL,
                    cache_status TEXT NOT NULL,
                    selected_kits_json TEXT NOT NULL,
                    blocked_kits_json TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    spec_adjudications_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );
                """
            )
            self._ensure_column(
                conn,
                table="compliance_receipts",
                column="spec_adjudications_json",
                ddl="ALTER TABLE compliance_receipts ADD COLUMN spec_adjudications_json TEXT NOT NULL DEFAULT '[]'",
            )
            row = conn.execute("SELECT singleton_id FROM ledger_state WHERE singleton_id = 1").fetchone()
            if row is None:
                now = _utc_now()
                conn.execute(
                    """
                    INSERT INTO ledger_state (
                        singleton_id, policy_epoch, stock_epoch, license_digest, stock_digest, updated_at
                    ) VALUES (1, 1, 1, ?, ?, ?)
                    """,
                    ("init-license", "init-stock", now),
                )
            self._recompute_digests_locked(conn, bump_policy=False, bump_stock=False)

    def _ensure_column(
        self,
        conn: sqlite3.Connection,
        *,
        table: str,
        column: str,
        ddl: str,
    ) -> None:
        """对已存在的旧库做幂等列迁移，缺失列时补齐。"""
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in existing:
            conn.execute(ddl)

    def _compute_license_digest(self, conn: sqlite3.Connection) -> str:
        lic_rows = conn.execute(
            """
            SELECT license_id, kit_id, status, expiry_date, version
            FROM device_licenses
            ORDER BY license_id ASC
            """
        ).fetchall()
        rule_rows = conn.execute(
            """
            SELECT rule_id, scope_type, target_id, rule_type, priority, action, active
            FROM suspension_rules
            ORDER BY rule_id ASC
            """
        ).fetchall()
        payload = {
            "licenses": [dict(r) for r in lic_rows],
            "rules": [dict(r) for r in rule_rows],
        }
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:16]

    def _compute_stock_digest(self, conn: sqlite3.Connection) -> str:
        lot_rows = conn.execute(
            """
            SELECT lot_id, kit_id, sterile_expiry, available_qty, status, measured_spec
            FROM sterile_lots
            ORDER BY lot_id ASC
            """
        ).fetchall()
        encoded = json.dumps([dict(r) for r in lot_rows], sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:16]

    def _recompute_digests_locked(
        self,
        conn: sqlite3.Connection,
        *,
        bump_policy: bool,
        bump_stock: bool,
    ) -> LedgerDigest:
        state = conn.execute(
            "SELECT policy_epoch, stock_epoch, license_digest, stock_digest FROM ledger_state WHERE singleton_id = 1"
        ).fetchone()
        new_policy_epoch = int(state["policy_epoch"]) + (1 if bump_policy else 0)
        new_stock_epoch = int(state["stock_epoch"]) + (1 if bump_stock else 0)
        lic_digest = self._compute_license_digest(conn)
        stk_digest = self._compute_stock_digest(conn)
        now = _utc_now()
        conn.execute(
            """
            UPDATE ledger_state
            SET policy_epoch = ?, stock_epoch = ?, license_digest = ?, stock_digest = ?, updated_at = ?
            WHERE singleton_id = 1
            """,
            (new_policy_epoch, new_stock_epoch, lic_digest, stk_digest, now),
        )
        return LedgerDigest(
            policy_epoch=new_policy_epoch,
            stock_epoch=new_stock_epoch,
            license_digest=lic_digest,
            stock_digest=stk_digest,
            updated_at=now,
        )

    def get_digest(self) -> LedgerDigest:
        with self._lock:
            row = self._conn.execute(
                "SELECT policy_epoch, stock_epoch, license_digest, stock_digest, updated_at "
                "FROM ledger_state WHERE singleton_id = 1"
            ).fetchone()
            return LedgerDigest(
                policy_epoch=int(row["policy_epoch"]),
                stock_epoch=int(row["stock_epoch"]),
                license_digest=str(row["license_digest"]),
                stock_digest=str(row["stock_digest"]),
                updated_at=str(row["updated_at"]),
            )

    def seed_from_catalog(self, catalog: dict[str, Any], suspension_pack: dict[str, Any]) -> LedgerDigest:
        now = _utc_now()
        with self.transaction() as conn:
            for lic in catalog.get("licenses", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO device_licenses (
                        license_id, kit_id, vendor_id, device_name, status, expiry_date,
                        version, approved_anatomies_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lic["license_id"],
                        lic["kit_id"],
                        lic["vendor_id"],
                        lic["device_name"],
                        lic["status"],
                        lic["expiry_date"],
                        int(lic.get("version", 1)),
                        json.dumps(lic.get("approved_anatomies", []), ensure_ascii=False),
                        now,
                    ),
                )
            for lot in catalog.get("sterile_lots", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO sterile_lots (
                        lot_id, kit_id, sterile_expiry, available_qty, warehouse_zone, measured_spec, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lot["lot_id"],
                        lot["kit_id"],
                        lot["sterile_expiry"],
                        int(lot["available_qty"]),
                        lot["warehouse_zone"],
                        float(lot["measured_spec"]),
                        lot.get("status", "AVAILABLE"),
                    ),
                )
            for rule in suspension_pack.get("rules", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO suspension_rules (
                        rule_id, scope_type, target_id, rule_type, priority, action, reason, issued_at, active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rule["rule_id"],
                        rule["scope_type"],
                        rule["target_id"],
                        rule["rule_type"],
                        int(rule["priority"]),
                        rule["action"],
                        rule["reason"],
                        rule.get("issued_at", now),
                        1 if rule.get("active", True) else 0,
                    ),
                )
            return self._recompute_digests_locked(conn, bump_policy=True, bump_stock=True)

    def list_licenses(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM device_licenses ORDER BY license_id ASC").fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["approved_anatomies"] = json.loads(item.pop("approved_anatomies_json"))
                result.append(item)
            return result

    def get_license(self, license_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM device_licenses WHERE license_id = ?", (license_id,)
            ).fetchone()
            if row is None:
                return None
            item = dict(row)
            item["approved_anatomies"] = json.loads(item.pop("approved_anatomies_json"))
            return item

    def update_license_optimistic(
        self,
        license_id: str,
        expected_version: int,
        new_status: str,
        new_expiry: str | None = None,
    ) -> tuple[dict[str, Any], LedgerDigest]:
        now = _utc_now()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT version, expiry_date FROM device_licenses WHERE license_id = ?",
                (license_id,),
            ).fetchone()
            if existing is None:
                raise OptimisticLockConflictError(license_id, expected_version, None)
            actual_version = int(existing["version"])
            expiry = new_expiry if new_expiry is not None else str(existing["expiry_date"])
            cursor = conn.execute(
                """
                UPDATE device_licenses
                SET status = ?, expiry_date = ?, version = version + 1, updated_at = ?
                WHERE license_id = ? AND version = ?
                """,
                (new_status, expiry, now, license_id, expected_version),
            )
            if cursor.rowcount != 1:
                raise OptimisticLockConflictError(license_id, expected_version, actual_version)
            digest = self._recompute_digests_locked(conn, bump_policy=True, bump_stock=False)
            conn.execute(
                "UPDATE recall_cache SET invalidated = 1 WHERE license_digest != ?",
                (digest.license_digest,),
            )
            updated = conn.execute(
                "SELECT * FROM device_licenses WHERE license_id = ?", (license_id,)
            ).fetchone()
            item = dict(updated)
            item["approved_anatomies"] = json.loads(item.pop("approved_anatomies_json"))
            return item, digest

    def list_suspension_rules(self, active_only: bool = True) -> list[dict[str, Any]]:
        with self._lock:
            query = "SELECT * FROM suspension_rules"
            if active_only:
                query += " WHERE active = 1"
            query += " ORDER BY rule_id ASC"
            rows = self._conn.execute(query).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["active"] = bool(item["active"])
                result.append(item)
            return result

    def upsert_suspension_rule(self, rule: dict[str, Any]) -> LedgerDigest:
        now = _utc_now()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO suspension_rules (
                    rule_id, scope_type, target_id, rule_type, priority, action, reason, issued_at, active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule["rule_id"],
                    rule["scope_type"],
                    rule["target_id"],
                    rule["rule_type"],
                    int(rule["priority"]),
                    rule["action"],
                    rule["reason"],
                    rule.get("issued_at", now),
                    1 if rule.get("active", True) else 0,
                ),
            )
            digest = self._recompute_digests_locked(conn, bump_policy=True, bump_stock=False)
            conn.execute(
                "UPDATE recall_cache SET invalidated = 1 WHERE license_digest != ?",
                (digest.license_digest,),
            )
            return digest

    def list_sterile_lots(self, kit_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if kit_id is None:
                rows = self._conn.execute("SELECT * FROM sterile_lots ORDER BY lot_id ASC").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM sterile_lots WHERE kit_id = ? ORDER BY lot_id ASC",
                    (kit_id,),
                ).fetchall()
            return [dict(r) for r in rows]

    def update_lot_stock(self, lot_id: str, available_qty: int, status: str = "AVAILABLE") -> LedgerDigest:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE sterile_lots SET available_qty = ?, status = ? WHERE lot_id = ?",
                (int(available_qty), status, lot_id),
            )
            digest = self._recompute_digests_locked(conn, bump_policy=False, bump_stock=True)
            conn.execute(
                "UPDATE recall_cache SET invalidated = 1 WHERE stock_digest != ?",
                (digest.stock_digest,),
            )
            return digest

    def get_recall_cache(
        self,
        requisition_fingerprint: str,
        license_digest: str,
        stock_digest: str,
    ) -> tuple[dict[str, Any] | None, int]:
        """读取有效召回缓存；同时作废同指纹下已过期的旧版本缓存并返回作废条数。"""
        with self.transaction() as conn:
            stale_cursor = conn.execute(
                """
                UPDATE recall_cache
                SET invalidated = 1
                WHERE requisition_fingerprint = ?
                  AND invalidated = 0
                  AND (license_digest != ? OR stock_digest != ?)
                """,
                (requisition_fingerprint, license_digest, stock_digest),
            )
            invalidated_now = stale_cursor.rowcount
            cache_key = f"{requisition_fingerprint}:{license_digest}:{stock_digest}"
            row = conn.execute(
                """
                SELECT payload_json FROM recall_cache
                WHERE cache_key = ? AND invalidated = 0
                """,
                (cache_key,),
            ).fetchone()
            if row is None:
                return None, invalidated_now
            return json.loads(row["payload_json"]), invalidated_now

    def put_recall_cache(
        self,
        requisition_fingerprint: str,
        license_digest: str,
        stock_digest: str,
        payload: dict[str, Any],
    ) -> str:
        cache_key = f"{requisition_fingerprint}:{license_digest}:{stock_digest}"
        now = _utc_now()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO recall_cache (
                    cache_key, requisition_fingerprint, license_digest, stock_digest,
                    payload_json, created_at, invalidated
                ) VALUES (?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    cache_key,
                    requisition_fingerprint,
                    license_digest,
                    stock_digest,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
        return cache_key

    def count_invalidated_cache_entries(self, requisition_fingerprint: str | None = None) -> int:
        with self._lock:
            if requisition_fingerprint is None:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM recall_cache WHERE invalidated = 1"
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM recall_cache WHERE requisition_fingerprint = ? AND invalidated = 1",
                    (requisition_fingerprint,),
                ).fetchone()
            return int(row["cnt"])

    def record_compliance_receipt(self, receipt: dict[str, Any]) -> None:
        now = _utc_now()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO compliance_receipts (
                    receipt_id, requisition_id, status_code, license_digest, stock_digest,
                    cache_status, selected_kits_json, blocked_kits_json, metrics_json,
                    spec_adjudications_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt["receipt_id"],
                    receipt["requisition_id"],
                    receipt["status_code"],
                    receipt["license_digest"],
                    receipt["stock_digest"],
                    receipt["cache_status"],
                    json.dumps(receipt.get("selected_kits", []), ensure_ascii=False),
                    json.dumps(receipt.get("blocked_kits", []), ensure_ascii=False),
                    json.dumps(receipt.get("metrics", {}), ensure_ascii=False),
                    json.dumps(receipt.get("spec_adjudications", []), ensure_ascii=False),
                    receipt.get("created_at", now),
                ),
            )

    def list_compliance_receipts(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM compliance_receipts
                ORDER BY created_at DESC, receipt_id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["selected_kits"] = json.loads(item.pop("selected_kits_json"))
                item["blocked_kits"] = json.loads(item.pop("blocked_kits_json"))
                item["metrics"] = json.loads(item.pop("metrics_json"))
                raw_spec = item.pop("spec_adjudications_json", "[]")
                item["spec_adjudications"] = json.loads(raw_spec) if raw_spec else []
                result.append(item)
            return result
