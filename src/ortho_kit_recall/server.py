"""标准库 ThreadingHTTPServer 诊断与业务 API 服务端。"""

from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from ortho_kit_recall.cli import OrthoKitEngine
from ortho_kit_recall.core import OptimisticLockConflictError

API_ROUTES: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "健康检查与当前注册证/库存摘要"},
    {"method": "GET", "path": "/routes", "summary": "列出全部服务端接口"},
    {"method": "GET", "path": "/api/licenses", "summary": "查询药监器械注册证与停售规则清单"},
    {"method": "GET", "path": "/api/audit", "summary": "查询合规核验回执与对账汇总"},
    {"method": "POST", "path": "/api/recall", "summary": "执行手术室耗材申请单多路召回与合规配额分配"},
    {"method": "POST", "path": "/api/suspensions", "summary": "发布应急停售/召回规则并自动失效旧缓存"},
    {"method": "POST", "path": "/api/licenses/update", "summary": "乐观锁校验更新注册证状态"},
)


def dispatch_request(
    engine: OrthoKitEngine,
    method: str,
    raw_path: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """无副作用路由分发器，供 ThreadingHTTPServer 与自动化测试共用。"""
    parsed = urlparse(raw_path)
    path = parsed.path.rstrip("/") or "/"
    query = parse_qs(parsed.query)
    verb = method.upper()
    body = payload or {}

    try:
        if verb == "GET" and path == "/healthz":
            digest = engine.license_sentinel.current_digest()
            return int(HTTPStatus.OK), {
                "status": "ok",
                "policy_epoch": digest.policy_epoch,
                "stock_epoch": digest.stock_epoch,
                "license_digest": digest.license_digest,
                "stock_digest": digest.stock_digest,
                "temperature": round(engine.rank_harmonizer.temperature, 4),
            }

        if verb == "GET" and path == "/routes":
            return int(HTTPStatus.OK), {"routes": list(API_ROUTES)}

        if verb == "GET" and path == "/api/licenses":
            return int(HTTPStatus.OK), {
                "digest": engine.license_sentinel.current_digest().combined_key(),
                "licenses": [rec.to_dict() for rec in engine.license_sentinel.list_licenses()],
                "rules": [rule.to_dict() for rule in engine.license_sentinel.list_rules(active_only=False)],
            }

        if verb == "GET" and path == "/api/audit":
            limit = int(query.get("limit", ["30"])[0])
            return int(HTTPStatus.OK), {
                "audit_summary": engine.compliance_log.reconcile_audit(limit=limit).to_dict(),
                "receipts": engine.compliance_log.list_receipts(limit=limit),
            }

        if verb == "POST" and path == "/api/recall":
            if "procedure_text" not in body:
                return int(HTTPStatus.BAD_REQUEST), {"error": "MISSING_FIELD", "detail": "缺少 procedure_text 字段"}
            req_payload = dict(body)
            req_payload.setdefault("requisition_id", "REQ-API-AUTO")
            ref_date = body.get("reference_date")
            result = engine.process_requisition(req_payload, reference_date=ref_date)
            return int(HTTPStatus.OK), result

        if verb == "POST" and path == "/api/suspensions":
            required = ("rule_id", "scope_type", "target_id", "rule_type", "priority", "action", "reason")
            missing = [k for k in required if k not in body]
            if missing:
                return int(HTTPStatus.BAD_REQUEST), {
                    "error": "MISSING_FIELD",
                    "detail": f"缺少停售令字段：{', '.join(missing)}",
                }
            result = engine.publish_suspension(body)
            return int(HTTPStatus.OK), result

        if verb == "POST" and path == "/api/licenses/update":
            required = ("license_id", "expected_version", "new_status")
            missing = [k for k in required if k not in body]
            if missing:
                return int(HTTPStatus.BAD_REQUEST), {
                    "error": "MISSING_FIELD",
                    "detail": f"缺少注册证更新字段：{', '.join(missing)}",
                }
            result = engine.update_license_status(
                license_id=str(body["license_id"]),
                expected_version=int(body["expected_version"]),
                new_status=str(body["new_status"]),
                new_expiry=body.get("new_expiry"),
            )
            return int(HTTPStatus.OK), result

        return int(HTTPStatus.NOT_FOUND), {"error": "NOT_FOUND", "path": path, "method": verb}

    except OptimisticLockConflictError as exc:
        return int(HTTPStatus.CONFLICT), {
            "error": "OPTIMISTIC_LOCK_CONFLICT",
            "license_id": exc.license_id,
            "expected_version": exc.expected_version,
            "actual_version": exc.actual_version,
            "detail": str(exc),
        }
    except (ValueError, KeyError, TypeError) as exc:
        return int(HTTPStatus.BAD_REQUEST), {"error": "INVALID_REQUEST", "detail": str(exc)}


def make_handler(engine: OrthoKitEngine) -> type[BaseHTTPRequestHandler]:
    class OrthoRequestHandler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, body: dict[str, Any]) -> None:
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            status_code, body = dispatch_request(engine, "GET", self.path, None)
            self._send_json(status_code, body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw_body.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("JSON 请求体必须为对象")
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                self._send_json(int(HTTPStatus.BAD_REQUEST), {"error": "INVALID_JSON", "detail": str(exc)})
                return
            status_code, body = dispatch_request(engine, "POST", self.path, payload)
            self._send_json(status_code, body)

        def log_message(self, format_str: str, *args: object) -> None:
            return

    return OrthoRequestHandler


def create_server(
    host: str,
    port: int,
    engine: OrthoKitEngine,
) -> ThreadingHTTPServer:
    handler_cls = make_handler(engine)
    return ThreadingHTTPServer((host, int(port)), handler_cls)


def main() -> int:
    parser = argparse.ArgumentParser(description="骨科耗材手术包多路召回与批件停售联动 HTTP 服务")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default=os.environ.get("ORTHO_DB_PATH", "data/implant_ledger.sqlite3"))
    parser.add_argument("--policy", default=os.environ.get("ORTHO_POLICY_PATH"))
    parser.add_argument("--data-dir", default=os.environ.get("ORTHO_DATA_DIR"))
    args = parser.parse_args()

    engine = OrthoKitEngine(
        db_path=args.db,
        policy_path=args.policy,
        data_dir=args.data_dir,
    )
    server = create_server(args.host, args.port, engine)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        engine.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
