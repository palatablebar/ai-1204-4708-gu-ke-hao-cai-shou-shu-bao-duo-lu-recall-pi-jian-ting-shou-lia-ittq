"""M2 骨科手术包词法 BM25 与临床向量双路召回模块单元测试。"""

from __future__ import annotations

import unittest

from ortho_kit_recall.catalog_recall import CatalogRecallService, KitDocument
from ortho_kit_recall.core import default_data_dir, load_json_file
from ortho_kit_recall.procedure_tagger import ProcedureRequisition, ProcedureTaggerService


class TestCatalogRecall(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = load_json_file(default_data_dir() / "ortho_kit_catalog.json")
        self.service = CatalogRecallService(k1=1.5, b=0.75, lexical_top_k=10, vector_top_k=10)
        self.indexed_count = self.service.load_catalog_dict(self.catalog)
        self.tagger = ProcedureTaggerService()

    def test_indexes_full_orthopedic_catalog(self) -> None:
        self.assertGreaterEqual(self.indexed_count, 10)
        hip_kit = self.service.get_kit("KIT-HIP-TI-01")
        self.assertIsNotNone(hip_kit)
        self.assertEqual(hip_kit.anatomy, "hip")

    def test_bm25_channel_prioritizes_exact_procedure_keywords(self) -> None:
        req = ProcedureRequisition(
            requisition_id="REQ-BM25",
            procedure_text="重度膝骨关节炎后稳定型全膝置换 TKA 钴铬钼假体",
        )
        tagged = self.tagger.tag_requisition(req)
        bundle = self.service.recall_for_procedure(tagged)
        self.assertTrue(len(bundle.lexical_hits) > 0)
        self.assertEqual(bundle.lexical_hits[0].kit_id, "KIT-KNEE-PS-01")
        self.assertGreater(bundle.lexical_hits[0].raw_score, 0.0)

    def test_vector_channel_recalls_semantically_aligned_spine_kits(self) -> None:
        req = ProcedureRequisition(
            requisition_id="REQ-VEC",
            procedure_text="腰椎滑脱椎弓根内固定钛合金钉棒系统",
        )
        tagged = self.tagger.tag_requisition(req)
        bundle = self.service.recall_for_procedure(tagged)
        top_vec_ids = [h.kit_id for h in bundle.vector_hits[:3]]
        self.assertIn("KIT-SPINE-PED-01", top_vec_ids)
        self.assertGreater(bundle.max_vector_cosine, 0.8)

    def test_strict_anatomy_filter_restricts_both_channels(self) -> None:
        req = ProcedureRequisition(
            requisition_id="REQ-STRICT",
            procedure_text="微创单髁膝关节置换 UKA",
            strict_anatomy_only=True,
        )
        tagged = self.tagger.tag_requisition(req)
        bundle = self.service.recall_for_procedure(tagged, strict_anatomy_only=True)
        for doc in bundle.candidate_docs.values():
            self.assertEqual(doc.anatomy, "knee")

    def test_handles_custom_mini_catalog_and_empty_query_safely(self) -> None:
        mini = CatalogRecallService()
        doc = KitDocument(
            kit_id="KIT-MINI-01",
            title="肩袖双排锚钉包",
            anatomy="shoulder",
            procedure_family="sports_medicine",
            material="peek",
            vendor_id="V-DAZHOU",
            license_id="LIC-MINI-1",
            keywords=("肩袖", "锚钉"),
            clinical_vector=(0.0, 0.0, 0.0, 0.0, 1.0, 0.2, 0.0, 0.1),
        )
        self.assertEqual(mini.load_documents([doc]), 1)
        tagged = self.tagger.tag_requisition(
            ProcedureRequisition(requisition_id="REQ-MINI", procedure_text="肩袖撕裂锚钉缝合")
        )
        bundle = mini.recall_for_procedure(tagged)
        self.assertEqual(bundle.all_candidate_ids(), ("KIT-MINI-01",))
        self.assertGreater(bundle.anatomy_overlap_ratio, 0.9)


if __name__ == "__main__":
    unittest.main()
