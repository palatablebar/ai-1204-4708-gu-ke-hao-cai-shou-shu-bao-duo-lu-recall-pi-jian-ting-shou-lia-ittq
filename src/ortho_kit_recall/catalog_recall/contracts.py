"""M2 双路召回模块的数据契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class KitDocument:
    """可检索的骨科手术包目录文档。"""

    kit_id: str
    title: str
    anatomy: str
    procedure_family: str
    material: str
    vendor_id: str
    license_id: str
    keywords: tuple[str, ...]
    clinical_vector: tuple[float, ...]
    spec_mm: dict[str, float] = field(default_factory=dict)
    unit_cost_cny: float = 0.0

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "KitDocument":
        return cls(
            kit_id=str(payload["kit_id"]),
            title=str(payload["title"]),
            anatomy=str(payload["anatomy"]),
            procedure_family=str(payload["procedure_family"]),
            material=str(payload["material"]),
            vendor_id=str(payload["vendor_id"]),
            license_id=str(payload["license_id"]),
            keywords=tuple(str(k) for k in payload.get("keywords", [])),
            clinical_vector=tuple(float(v) for v in payload.get("clinical_vector", [])),
            spec_mm={str(k): float(v) for k, v in (payload.get("spec_mm") or {}).items()},
            unit_cost_cny=float(payload.get("unit_cost_cny", 0.0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kit_id": self.kit_id,
            "title": self.title,
            "anatomy": self.anatomy,
            "procedure_family": self.procedure_family,
            "material": self.material,
            "vendor_id": self.vendor_id,
            "license_id": self.license_id,
            "unit_cost_cny": self.unit_cost_cny,
        }


@dataclass(frozen=True)
class RecallChannelHit:
    """单通道（BM25 或临床向量）召回命中项。"""

    kit_id: str
    channel: str
    raw_score: float
    rank: int
    matched_terms: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "kit_id": self.kit_id,
            "channel": self.channel,
            "raw_score": round(self.raw_score, 6),
            "rank": self.rank,
            "matched_terms": list(self.matched_terms),
        }


@dataclass(frozen=True)
class RecallBundle:
    """双路召回聚合结果，供合规过滤与异构融合阶段消费。"""

    requisition_id: str
    lexical_hits: tuple[RecallChannelHit, ...]
    vector_hits: tuple[RecallChannelHit, ...]
    candidate_docs: dict[str, KitDocument]
    max_vector_cosine: float
    anatomy_overlap_ratio: float

    def all_candidate_ids(self) -> tuple[str, ...]:
        ordered: list[str] = []
        seen: set[str] = set()
        for hit in (*self.lexical_hits, *self.vector_hits):
            if hit.kit_id not in seen:
                seen.add(hit.kit_id)
                ordered.append(hit.kit_id)
        return tuple(ordered)

    def to_dict(self) -> dict[str, Any]:
        return {
            "requisition_id": self.requisition_id,
            "lexical_count": len(self.lexical_hits),
            "vector_count": len(self.vector_hits),
            "candidate_count": len(self.candidate_docs),
            "max_vector_cosine": round(self.max_vector_cosine, 4),
            "anatomy_overlap_ratio": round(self.anatomy_overlap_ratio, 4),
            "lexical_hits": [h.to_dict() for h in self.lexical_hits],
            "vector_hits": [h.to_dict() for h in self.vector_hits],
        }
