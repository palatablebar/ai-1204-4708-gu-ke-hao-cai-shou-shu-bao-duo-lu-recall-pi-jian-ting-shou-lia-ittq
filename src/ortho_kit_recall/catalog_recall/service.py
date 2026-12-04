"""M2 手术包目录双路召回服务门面。"""

from __future__ import annotations

from typing import Any, Iterable

from ortho_kit_recall.procedure_tagger.contracts import TaggedProcedure

from .contracts import KitDocument, RecallBundle
from .dual_retriever import DualChannelRetriever


class CatalogRecallService:
    """对外提供手术包建库索引与 BM25+临床向量双路召回能力。"""

    def __init__(
        self,
        k1: float = 1.5,
        b: float = 0.75,
        lexical_top_k: int = 12,
        vector_top_k: int = 12,
    ) -> None:
        self._retriever = DualChannelRetriever(k1=k1, b=b)
        self._lexical_top_k = lexical_top_k
        self._vector_top_k = vector_top_k

    def load_catalog_dict(self, catalog: dict[str, Any]) -> int:
        docs = [KitDocument.from_dict(item) for item in catalog.get("kits", [])]
        return self._retriever.index_documents(docs)

    def load_documents(self, documents: Iterable[KitDocument]) -> int:
        return self._retriever.index_documents(documents)

    def get_kit(self, kit_id: str) -> KitDocument | None:
        return self._retriever.get_document(kit_id)

    def list_kits(self) -> list[KitDocument]:
        return self._retriever.all_documents()

    def recall_for_procedure(
        self,
        tagged: TaggedProcedure,
        strict_anatomy_only: bool = False,
        lexical_top_k: int | None = None,
        vector_top_k: int | None = None,
    ) -> RecallBundle:
        return self._retriever.retrieve(
            tagged=tagged,
            lexical_top_k=lexical_top_k or self._lexical_top_k,
            vector_top_k=vector_top_k or self._vector_top_k,
            strict_anatomy_only=strict_anatomy_only,
        )
