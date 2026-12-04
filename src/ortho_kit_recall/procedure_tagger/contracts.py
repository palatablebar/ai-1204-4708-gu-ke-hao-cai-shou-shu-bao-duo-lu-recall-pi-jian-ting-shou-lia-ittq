"""M1 术式标签模块的数据契约定义。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ProcedureRequisition:
    """手术室耗材申请单原始输入。"""

    requisition_id: str
    procedure_text: str
    or_room: str = "OR-01"
    demand_qty: int = 1
    top_k: int = 3
    requested_spec_mm: float | None = None
    vendor_weights: dict[str, float] = field(default_factory=dict)
    strict_anatomy_only: bool = False
    historical_spec_samples: tuple[float, ...] = ()
    historical_structured_samples: tuple[dict[str, Any], ...] = ()
    relevant_kit_ids: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ProcedureRequisition":
        raw_weights = payload.get("vendor_weights") or {}
        weights = {str(k): float(v) for k, v in raw_weights.items()}
        raw_samples = payload.get("historical_spec_samples") or []
        samples = tuple(float(x) for x in raw_samples)
        structured = tuple(
            dict(item) for item in (payload.get("historical_structured_samples") or [])
        )
        raw_rel = payload.get("relevant_kit_ids") or []
        rel_ids = tuple(str(x) for x in raw_rel)
        spec_val = payload.get("requested_spec_mm")
        return cls(
            requisition_id=str(payload["requisition_id"]),
            procedure_text=str(payload["procedure_text"]),
            or_room=str(payload.get("or_room", "OR-01")),
            demand_qty=max(1, int(payload.get("demand_qty", 1))),
            top_k=max(1, int(payload.get("top_k", 3))),
            requested_spec_mm=float(spec_val) if spec_val is not None else None,
            vendor_weights=weights,
            strict_anatomy_only=bool(payload.get("strict_anatomy_only", False)),
            historical_spec_samples=samples,
            historical_structured_samples=structured,
            relevant_kit_ids=rel_ids,
        )

    def fingerprint(self) -> str:
        body = {
            "procedure_text": self.procedure_text.strip(),
            "demand_qty": self.demand_qty,
            "top_k": self.top_k,
            "requested_spec_mm": self.requested_spec_mm,
            "vendor_weights": sorted(self.vendor_weights.items()),
            "strict_anatomy_only": self.strict_anatomy_only,
            # 历史样本（含补录）纳入指纹：补录同类样本导致规格改判时，旧配额缓存自然失效。
            "historical_spec_samples": tuple(round(float(x), 6) for x in self.historical_spec_samples),
            "historical_structured_samples": tuple(
                sorted(
                    (
                        str(item.get("anatomy", "unknown")),
                        str(item.get("procedure_family", "unknown")),
                        str(item.get("material", "unknown")),
                        round(float(item["measured_spec"]), 6),
                    )
                    for item in self.historical_structured_samples
                )
            ),
        }
        raw = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]


@dataclass(frozen=True)
class TaggingDiagnostics:
    """术式解析过程中的规则命中与域外风险诊断。"""

    matched_anatomy_terms: tuple[str, ...]
    matched_material_terms: tuple[str, ...]
    out_of_domain_terms: tuple[str, ...]
    extracted_mm_values: tuple[float, ...]
    anatomy_confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "matched_anatomy_terms": list(self.matched_anatomy_terms),
            "matched_material_terms": list(self.matched_material_terms),
            "out_of_domain_terms": list(self.out_of_domain_terms),
            "extracted_mm_values": list(self.extracted_mm_values),
            "anatomy_confidence": round(self.anatomy_confidence, 4),
        }


@dataclass(frozen=True)
class TaggedProcedure:
    """标准化后的骨科手术标签与临床特征向量。"""

    requisition_id: str
    raw_text: str
    anatomy: str
    laterality: str
    procedure_family: str
    materials: tuple[str, ...]
    is_revision: bool
    normalized_tokens: tuple[str, ...]
    clinical_vector: tuple[float, ...]
    requested_spec_mm: float | None
    in_domain_orthopedics: bool
    diagnostics: TaggingDiagnostics

    def to_dict(self) -> dict[str, Any]:
        return {
            "requisition_id": self.requisition_id,
            "raw_text": self.raw_text,
            "anatomy": self.anatomy,
            "laterality": self.laterality,
            "procedure_family": self.procedure_family,
            "materials": list(self.materials),
            "is_revision": self.is_revision,
            "normalized_tokens": list(self.normalized_tokens),
            "clinical_vector": [round(v, 4) for v in self.clinical_vector],
            "requested_spec_mm": self.requested_spec_mm,
            "in_domain_orthopedics": self.in_domain_orthopedics,
            "diagnostics": self.diagnostics.to_dict(),
        }
