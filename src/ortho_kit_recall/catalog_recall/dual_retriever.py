"""骨科手术包 Okapi BM25 倒排索引与临床适配余弦向量双路检索引擎。"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable

from ortho_kit_recall.procedure_tagger.contracts import TaggedProcedure

from .contracts import KitDocument, RecallBundle, RecallChannelHit

ASCII_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9\-_]{1,}")
CJK_RE = re.compile(r"[\u4e00-\u9fa5]{2,}")


def _extract_doc_terms(doc: KitDocument) -> list[str]:
    terms: list[str] = []
    sources = [doc.title, doc.anatomy, doc.procedure_family, doc.material, *doc.keywords]
    for piece in sources:
        lowered = piece.strip().lower()
        if not lowered:
            continue
        terms.append(lowered)
        for token in ASCII_RE.findall(lowered):
            terms.append(token)
        for run in CJK_RE.findall(piece):
            if len(run) <= 5:
                terms.append(run)
            for idx in range(len(run) - 1):
                terms.append(run[idx : idx + 2])
    return terms


def _l2_normalize(vector: tuple[float, ...]) -> tuple[float, ...]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm <= 1e-12:
        return tuple(0.0 for _ in vector)
    return tuple(v / norm for v in vector)


def _cosine_similarity(vec_a: tuple[float, ...], vec_b: tuple[float, ...]) -> float:
    if not vec_a or len(vec_a) != len(vec_b):
        return 0.0
    return sum(a * b for a, b in zip(vec_a, vec_b))


class DualChannelRetriever:
    """BM25 词法倒排 + 临床适配稠密向量双路召回器。"""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = float(k1)
        self.b = float(b)
        self._docs: dict[str, KitDocument] = {}
        self._doc_tf: dict[str, Counter[str]] = {}
        self._doc_len: dict[str, int] = {}
        self._postings: dict[str, set[str]] = {}
        self._idf: dict[str, float] = {}
        self._norm_vectors: dict[str, tuple[float, ...]] = {}
        self._avg_doc_len: float = 1.0

    def index_documents(self, documents: Iterable[KitDocument]) -> int:
        self._docs.clear()
        self._doc_tf.clear()
        self._doc_len.clear()
        self._postings.clear()
        self._idf.clear()
        self._norm_vectors.clear()

        for doc in documents:
            self._docs[doc.kit_id] = doc
            terms = _extract_doc_terms(doc)
            tf = Counter(terms)
            self._doc_tf[doc.kit_id] = tf
            self._doc_len[doc.kit_id] = max(1, len(terms))
            for term in tf:
                self._postings.setdefault(term, set()).add(doc.kit_id)
            self._norm_vectors[doc.kit_id] = _l2_normalize(doc.clinical_vector)

        doc_count = len(self._docs)
        if doc_count == 0:
            self._avg_doc_len = 1.0
            return 0

        self._avg_doc_len = sum(self._doc_len.values()) / doc_count
        for term, doc_ids in self._postings.items():
            df = len(doc_ids)
            self._idf[term] = math.log(1.0 + (doc_count - df + 0.5) / (df + 0.5))
        return doc_count

    def get_document(self, kit_id: str) -> KitDocument | None:
        return self._docs.get(kit_id)

    def all_documents(self) -> list[KitDocument]:
        return [self._docs[k] for k in sorted(self._docs)]

    def search_bm25(
        self,
        query_tokens: tuple[str, ...],
        top_k: int = 10,
        allowed_anatomy: str | None = None,
    ) -> tuple[RecallChannelHit, ...]:
        if not self._docs or not query_tokens:
            return ()

        unique_tokens = list(dict.fromkeys(tok.lower() for tok in query_tokens if tok))
        scores: dict[str, float] = {}
        matched_map: dict[str, list[str]] = {}

        for token in unique_tokens:
            posting = self._postings.get(token)
            if not posting:
                continue
            idf = self._idf.get(token, 0.0)
            for kit_id in posting:
                doc = self._docs[kit_id]
                if allowed_anatomy and doc.anatomy != allowed_anatomy:
                    continue
                tf = self._doc_tf[kit_id][token]
                dl = self._doc_len[kit_id]
                denom = tf + self.k1 * (1.0 - self.b + self.b * dl / self._avg_doc_len)
                increment = idf * (tf * (self.k1 + 1.0)) / max(denom, 1e-9)
                scores[kit_id] = scores.get(kit_id, 0.0) + increment
                matched_map.setdefault(kit_id, []).append(token)

        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))[: max(1, top_k)]
        return tuple(
            RecallChannelHit(
                kit_id=kit_id,
                channel="bm25",
                raw_score=score,
                rank=idx,
                matched_terms=tuple(matched_map.get(kit_id, ())),
            )
            for idx, (kit_id, score) in enumerate(ranked, start=1)
        )

    def search_vector(
        self,
        query_vector: tuple[float, ...],
        top_k: int = 10,
        allowed_anatomy: str | None = None,
    ) -> tuple[RecallChannelHit, ...]:
        if not self._docs or not query_vector:
            return ()
        norm_query = _l2_normalize(query_vector)
        scored: list[tuple[str, float]] = []
        for kit_id, doc in self._docs.items():
            if allowed_anatomy and doc.anatomy != allowed_anatomy:
                continue
            sim = _cosine_similarity(norm_query, self._norm_vectors[kit_id])
            if sim > 0.0:
                scored.append((kit_id, sim))
        ranked = sorted(scored, key=lambda item: (-item[1], item[0]))[: max(1, top_k)]
        return tuple(
            RecallChannelHit(
                kit_id=kit_id,
                channel="vector",
                raw_score=sim,
                rank=idx,
                matched_terms=(),
            )
            for idx, (kit_id, sim) in enumerate(ranked, start=1)
        )

    def retrieve(
        self,
        tagged: TaggedProcedure,
        lexical_top_k: int = 12,
        vector_top_k: int = 12,
        strict_anatomy_only: bool = False,
    ) -> RecallBundle:
        anatomy_filter = tagged.anatomy if (strict_anatomy_only and tagged.anatomy != "unknown") else None
        lex_hits = self.search_bm25(tagged.normalized_tokens, top_k=lexical_top_k, allowed_anatomy=anatomy_filter)
        vec_hits = self.search_vector(tagged.clinical_vector, top_k=vector_top_k, allowed_anatomy=anatomy_filter)

        candidate_docs: dict[str, KitDocument] = {}
        for hit in (*lex_hits, *vec_hits):
            if hit.kit_id in self._docs:
                candidate_docs[hit.kit_id] = self._docs[hit.kit_id]

        max_cos = max((hit.raw_score for hit in vec_hits), default=0.0)
        if tagged.anatomy == "unknown" or not candidate_docs:
            overlap_ratio = 0.0
        else:
            top_ids = list(dict.fromkeys([*(h.kit_id for h in lex_hits[:5]), *(h.kit_id for h in vec_hits[:5])]))
            matching = sum(1 for cid in top_ids if self._docs[cid].anatomy == tagged.anatomy)
            overlap_ratio = matching / max(1, len(top_ids))

        return RecallBundle(
            requisition_id=tagged.requisition_id,
            lexical_hits=lex_hits,
            vector_hits=vec_hits,
            candidate_docs=candidate_docs,
            max_vector_cosine=max_cos,
            anatomy_overlap_ratio=overlap_ratio,
        )
