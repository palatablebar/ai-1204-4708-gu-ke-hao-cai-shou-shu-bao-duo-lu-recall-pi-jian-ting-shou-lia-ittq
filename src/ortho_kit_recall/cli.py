"""命令行入口与七模块编排引擎（demo / degraded / suspend / recall / audit）。"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

from ortho_kit_recall.catalog_recall import CatalogRecallService
from ortho_kit_recall.compliance_log import ComplianceLogService
from ortho_kit_recall.core import (
    ImplantLedger,
    OptimisticLockConflictError,
    default_data_dir,
    default_policy_path,
    load_json_file,
)
from ortho_kit_recall.license_sentinel import LicenseSentinelService, SuspensionRule
from ortho_kit_recall.procedure_tagger import ProcedureRequisition, ProcedureTaggerService
from ortho_kit_recall.quota_selector import QuotaSelectorService
from ortho_kit_recall.rank_harmonizer import RankHarmonizerService
from ortho_kit_recall.sterile_stock import SterileStockService


class OrthoKitEngine:
    """串联 M1..M7 七个独立业务模块与 SQLite WAL 账本的顶层编排器。"""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        policy_path: str | Path | None = None,
        data_dir: str | Path | None = None,
        auto_seed: bool = True,
    ) -> None:
        self.policy_path = Path(policy_path) if policy_path else default_policy_path()
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.policy = load_json_file(self.policy_path)
        self.catalog = load_json_file(self.data_dir / "ortho_kit_catalog.json")
        self.suspension_pack = load_json_file(self.data_dir / "suspension_orders.json")

        self.ledger = ImplantLedger(db_path)
        if auto_seed and not self.ledger.list_licenses():
            self.ledger.seed_from_catalog(self.catalog, self.suspension_pack)

        bm25_cfg = self.policy.get("bm25", {})
        stock_cfg = self.policy.get("sterile_stock", {})
        vendor_weights = {
            str(v["vendor_id"]): float(v.get("default_weight", 0.25))
            for v in self.catalog.get("vendors", [])
        }

        self.tagger = ProcedureTaggerService()
        self.catalog_recall = CatalogRecallService(
            k1=float(bm25_cfg.get("k1", 1.5)),
            b=float(bm25_cfg.get("b", 0.75)),
            lexical_top_k=int(bm25_cfg.get("lexical_top_k", 15)),
            vector_top_k=int(bm25_cfg.get("vector_top_k", 15)),
        )
        self.catalog_recall.load_catalog_dict(self.catalog)
        self.kit_docs = {doc.kit_id: doc for doc in self.catalog_recall.list_kits()}

        self.license_sentinel = LicenseSentinelService(
            ledger=self.ledger,
            priority_overrides=self.policy.get("license_priority"),
        )
        self.sterile_stock = SterileStockService(
            ledger=self.ledger,
            min_shelf_life_days=int(stock_cfg.get("min_shelf_life_days", 14)),
            max_spec_zscore=float(stock_cfg.get("max_spec_zscore", 3.2)),
            spec_baseline_min_samples=int(stock_cfg.get("spec_baseline_min_samples", 4)),
            spec_soft_tolerance_mm=float(stock_cfg.get("spec_soft_tolerance_mm", 2.0)),
            spec_hard_tolerance_mm=float(stock_cfg.get("spec_hard_tolerance_mm", 6.0)),
            spec_rerank_penalty_weight=float(stock_cfg.get("spec_rerank_penalty_weight", 0.18)),
        )
        self.rank_harmonizer = RankHarmonizerService(policy_fusion=self.policy.get("fusion"))
        self.calibration_report = self.rank_harmonizer.fit_calibration(
            self.policy.get("calibration_reference_pairs", [])
        )
        self.quota_selector = QuotaSelectorService(
            ledger=self.ledger,
            license_sentinel=self.license_sentinel,
            default_vendor_weights=vendor_weights,
        )
        self.compliance_log = ComplianceLogService(ledger=self.ledger)
        self.default_reference_date = str(stock_cfg.get("default_reference_date", "2026-06-15"))

    def close(self) -> None:
        self.ledger.close()

    def process_requisition(
        self,
        requisition: ProcedureRequisition | dict[str, Any],
        reference_date: str | None = None,
    ) -> dict[str, Any]:
        req = (
            requisition
            if isinstance(requisition, ProcedureRequisition)
            else ProcedureRequisition.from_dict(requisition)
        )
        ref_date = reference_date or self.default_reference_date
        tagged = self.tagger.tag_requisition(req)
        recall_bundle = self.catalog_recall.recall_for_procedure(
            tagged=tagged,
            strict_anatomy_only=req.strict_anatomy_only,
        )

        candidate_ids = recall_bundle.all_candidate_ids()
        verdicts = self.license_sentinel.evaluate_batch(candidate_ids, reference_date=ref_date)
        clearances = self.sterile_stock.filter_candidates(
            verdicts=verdicts,
            reference_date=ref_date,
            tagged=tagged,
            requested_spec_mm=tagged.requested_spec_mm,
            historical_spec_samples=req.historical_spec_samples,
            historical_structured_samples=req.historical_structured_samples,
            kit_docs=self.kit_docs,
        )

        def _compute_ranking():
            return self.rank_harmonizer.harmonize(
                tagged=tagged,
                recall_bundle=recall_bundle,
                clearances=clearances,
                top_k=req.top_k,
            )

        plan, ranking = self.quota_selector.select_with_cache(
            requisition_id=req.requisition_id,
            requisition_fingerprint=req.fingerprint(),
            demand_qty=req.demand_qty,
            vendor_weights=req.vendor_weights,
            ranking_supplier=_compute_ranking,
        )
        receipt = self.compliance_log.log_fulfillment(
            plan=plan,
            verdicts=verdicts,
            clearances=clearances,
            relevant_kit_ids=req.relevant_kit_ids,
            top_k=req.top_k,
        )
        return {
            "requisition_id": req.requisition_id,
            "tagged_procedure": tagged.to_dict(),
            "quota_plan": plan.to_dict(),
            "compliance_receipt": receipt.to_dict(),
            "calibration": self.calibration_report.to_dict(),
            "recomputed": ranking is not None,
        }

    def publish_suspension(self, rule_payload: dict[str, Any]) -> dict[str, Any]:
        rule = SuspensionRule.from_dict(rule_payload)
        digest = self.license_sentinel.publish_suspension_order(rule)
        return {
            "rule": rule.to_dict(),
            "policy_epoch": digest.policy_epoch,
            "license_digest": digest.license_digest,
            "stock_digest": digest.stock_digest,
            "invalidated_cache_entries": self.ledger.count_invalidated_cache_entries(),
        }

    def update_license_status(
        self,
        license_id: str,
        expected_version: int,
        new_status: str,
        new_expiry: str | None = None,
    ) -> dict[str, Any]:
        record, digest = self.license_sentinel.update_license_status(
            license_id=license_id,
            expected_version=expected_version,
            new_status=new_status,
            new_expiry=new_expiry,
        )
        return {
            "license": record.to_dict(),
            "policy_epoch": digest.policy_epoch,
            "license_digest": digest.license_digest,
            "stock_digest": digest.stock_digest,
        }

    def run_scenario_file(self, filename: str) -> dict[str, Any]:
        pack = load_json_file(self.data_dir / filename)
        ref_date = str(pack.get("reference_date", self.default_reference_date))
        results = [
            self.process_requisition(item, reference_date=ref_date)
            for item in pack.get("requisitions", [])
        ]
        return {
            "scenario": pack.get("scenario", filename),
            "reference_date": ref_date,
            "processed_count": len(results),
            "results": results,
            "audit_summary": self.compliance_log.reconcile_audit().to_dict(),
        }

    def run_demo(self) -> dict[str, Any]:
        baseline = self.run_scenario_file("baseline_requisitions.json")
        pack = load_json_file(self.data_dir / "baseline_requisitions.json")
        first_req = pack["requisitions"][0]
        ref_date = str(pack.get("reference_date", self.default_reference_date))

        cached_repeat = self.process_requisition(first_req, reference_date=ref_date)
        suspension_event = self.publish_suspension(
            {
                "rule_id": "RULE-DEMO-EMERG-HIP01",
                "scope_type": "KIT",
                "target_id": "KIT-HIP-TI-01",
                "rule_type": "NATIONAL_RECALL",
                "priority": 100,
                "action": "BLOCK",
                "reason": "演示应急停售：生物柄表面涂层批次复检",
                "active": True,
            }
        )
        after_suspension = self.process_requisition(first_req, reference_date=ref_date)
        return {
            "baseline": baseline,
            "cache_hit_verification": {
                "cache_status": cached_repeat["quota_plan"]["cache_status"],
                "selected_kits": [k["kit_id"] for k in cached_repeat["quota_plan"]["allocations"]],
            },
            "emergency_suspension": suspension_event,
            "post_suspension_recall": {
                "cache_status": after_suspension["quota_plan"]["cache_status"],
                "selected_kits": [k["kit_id"] for k in after_suspension["quota_plan"]["allocations"]],
                "blocked_kits": after_suspension["compliance_receipt"]["blocked_kits"],
            },
            "audit_summary": self.compliance_log.reconcile_audit().to_dict(),
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ortho-kit-recall",
        description="骨科耗材手术包多路召回与批件停售联动引擎 CLI",
    )
    parser.add_argument("--db", default=None, help="SQLite WAL 台账路径（默认使用临时或环境变量路径）")
    parser.add_argument("--policy", default=None, help="策略配置文件路径")
    parser.add_argument("--data-dir", default=None, help="样例目录路径")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="执行标准骨科手术包召回与应急停售联动演示")
    sub.add_parser("degraded", help="执行脏数据/OOD/全停售/过期批号降级场景演练")

    p_recall = sub.add_parser("recall", help="对单条手术室耗材申请单执行多路召回与合规核验")
    p_recall.add_argument("--req-id", default="REQ-CLI-001", help="申请单编号")
    p_recall.add_argument("--procedure", required=True, help="手术名称与术式描述")
    p_recall.add_argument("--demand-qty", type=int, default=4, help="申领手术包数量")
    p_recall.add_argument("--top-k", type=int, default=3, help="返回候选包数量上限")
    p_recall.add_argument("--spec-mm", type=float, default=None, help="目标规格尺寸（mm）")
    p_recall.add_argument("--reference-date", default="2026-06-15", help="灭菌效期校验基准日期")

    p_susp = sub.add_parser("suspend", help="发布应急停售/召回令或乐观锁更新注册证状态")
    p_susp.add_argument("--rule-id", default=None, help="停售规则编号")
    p_susp.add_argument("--scope-type", default="KIT", choices=["KIT", "LICENSE", "VENDOR", "LOT"])
    p_susp.add_argument("--target-id", default=None, help="拦截目标编号")
    p_susp.add_argument("--rule-type", default="NATIONAL_RECALL", help="规则级别")
    p_susp.add_argument("--priority", type=int, default=100, help="规则显式优先级")
    p_susp.add_argument("--reason", default="药监应急停售通知", help="停售原因")
    p_susp.add_argument("--license-id", default=None, help="待更新注册证编号（乐观锁更新模式）")
    p_susp.add_argument("--expected-version", type=int, default=None, help="注册证期望版本号")
    p_susp.add_argument("--new-status", default="SUSPENDED", help="注册证目标状态")

    p_audit = sub.add_parser("audit", help="输出当前 SQLite 账本摘要与合规回执对账报表")
    p_audit.add_argument("--limit", type=int, default=20, help="返回最近回执条数")
    return parser


def _resolve_db_path(cli_db: str | None, command: str) -> str:
    if cli_db:
        return cli_db
    env_db = os.environ.get("ORTHO_DB_PATH")
    if env_db:
        return env_db
    if command in {"demo", "degraded"}:
        return ":memory:"
    return str(Path(tempfile.gettempdir()) / "ortho_kit_recall_ledger.sqlite3")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    db_path = _resolve_db_path(args.db, args.command)
    engine = OrthoKitEngine(
        db_path=db_path,
        policy_path=args.policy,
        data_dir=args.data_dir,
    )
    try:
        if args.command == "demo":
            output = engine.run_demo()
        elif args.command == "degraded":
            output = engine.run_scenario_file("degraded_requisitions.json")
        elif args.command == "recall":
            output = engine.process_requisition(
                {
                    "requisition_id": args.req_id,
                    "procedure_text": args.procedure,
                    "demand_qty": args.demand_qty,
                    "top_k": args.top_k,
                    "requested_spec_mm": args.spec_mm,
                },
                reference_date=args.reference_date,
            )
        elif args.command == "suspend":
            if args.license_id and args.expected_version is not None:
                output = engine.update_license_status(
                    license_id=args.license_id,
                    expected_version=args.expected_version,
                    new_status=args.new_status,
                )
            elif args.rule_id and args.target_id:
                output = engine.publish_suspension(
                    {
                        "rule_id": args.rule_id,
                        "scope_type": args.scope_type,
                        "target_id": args.target_id,
                        "rule_type": args.rule_type,
                        "priority": args.priority,
                        "action": "BLOCK_LOT" if args.scope_type == "LOT" else "BLOCK",
                        "reason": args.reason,
                        "active": True,
                    }
                )
            else:
                parser.error("suspend 需指定 --rule-id 与 --target-id，或指定 --license-id 与 --expected-version")
        elif args.command == "audit":
            output = {
                "audit_summary": engine.compliance_log.reconcile_audit(limit=args.limit).to_dict(),
                "recent_receipts": engine.compliance_log.list_receipts(limit=args.limit),
            }
        else:
            parser.error(f"未知命令：{args.command}")
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except OptimisticLockConflictError as exc:
        err = {"error": "OPTIMISTIC_LOCK_CONFLICT", "detail": str(exc)}
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 2
    finally:
        engine.close()


if __name__ == "__main__":
    raise SystemExit(main())
