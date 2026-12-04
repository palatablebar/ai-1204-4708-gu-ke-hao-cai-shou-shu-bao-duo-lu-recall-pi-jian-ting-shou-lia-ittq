"""M1 手术术式解析服务门面。"""

from __future__ import annotations

from typing import Iterable

from .anatomy_parser import OrthoAnatomyParser
from .contracts import ProcedureRequisition, TaggedProcedure


class ProcedureTaggerService:
    """对外暴露的骨科手术术式解析与标签化服务。"""

    def __init__(self, parser: OrthoAnatomyParser | None = None) -> None:
        self._parser = parser or OrthoAnatomyParser()

    def tag_requisition(self, requisition: ProcedureRequisition) -> TaggedProcedure:
        if not requisition.procedure_text or not requisition.procedure_text.strip():
            raise ValueError(f"申请单 {requisition.requisition_id} 缺少手术名称描述")
        return self._parser.parse(requisition)

    def tag_from_payload(self, payload: dict[str, object]) -> tuple[ProcedureRequisition, TaggedProcedure]:
        req = ProcedureRequisition.from_dict(payload)
        tagged = self.tag_requisition(req)
        return req, tagged

    def tag_many(self, requisitions: Iterable[ProcedureRequisition]) -> list[TaggedProcedure]:
        results: list[TaggedProcedure] = []
        for req in requisitions:
            results.append(self.tag_requisition(req))
        return results

    def summarize_coverage(self, tagged_items: Iterable[TaggedProcedure]) -> dict[str, object]:
        items = list(tagged_items)
        total = len(items)
        in_domain = sum(1 for item in items if item.in_domain_orthopedics)
        by_anatomy: dict[str, int] = {}
        for item in items:
            by_anatomy[item.anatomy] = by_anatomy.get(item.anatomy, 0) + 1
        return {
            "total": total,
            "in_domain": in_domain,
            "out_of_domain": total - in_domain,
            "by_anatomy": by_anatomy,
        }
