"""M1 手术术式解析与标准化标签模块单元测试。"""

from __future__ import annotations

import unittest

from ortho_kit_recall.procedure_tagger import ProcedureRequisition, ProcedureTaggerService


class TestProcedureTagger(unittest.TestCase):
    def setUp(self) -> None:
        self.service = ProcedureTaggerService()

    def test_extracts_hip_arthroplasty_anatomy_material_and_spec(self) -> None:
        req = ProcedureRequisition(
            requisition_id="REQ-T1",
            procedure_text="右侧股骨颈骨折初次生物型全髋关节置换术 THA 钛合金柄 52mm",
        )
        tagged = self.service.tag_requisition(req)
        self.assertEqual(tagged.anatomy, "hip")
        self.assertEqual(tagged.laterality, "right")
        self.assertEqual(tagged.procedure_family, "arthroplasty")
        self.assertIn("titanium", tagged.materials)
        self.assertAlmostEqual(tagged.requested_spec_mm or 0.0, 52.0, places=3)
        self.assertTrue(tagged.in_domain_orthopedics)
        self.assertEqual(len(tagged.clinical_vector), 8)
        self.assertGreater(tagged.clinical_vector[0], 0.5)

    def test_detects_revision_flag_and_ceramic_material(self) -> None:
        req = ProcedureRequisition(
            requisition_id="REQ-T2",
            procedure_text="左髋关节假体松动翻修术 陶对陶球头 36mm",
        )
        tagged = self.service.tag_requisition(req)
        self.assertEqual(tagged.anatomy, "hip")
        self.assertEqual(tagged.laterality, "left")
        self.assertTrue(tagged.is_revision)
        self.assertEqual(tagged.procedure_family, "revision_arthroplasty")
        self.assertIn("ceramic", tagged.materials)
        self.assertGreater(tagged.clinical_vector[7], 0.4)

    def test_detects_non_orthopedic_ood_procedure(self) -> None:
        req = ProcedureRequisition(
            requisition_id="REQ-T3",
            procedure_text="经导管主动脉瓣置换术 TAVR 心脏瓣膜植入",
        )
        tagged = self.service.tag_requisition(req)
        self.assertFalse(tagged.in_domain_orthopedics)
        self.assertEqual(tagged.anatomy, "unknown")
        self.assertTrue(len(tagged.diagnostics.out_of_domain_terms) >= 1)

    def test_rejects_blank_procedure_text(self) -> None:
        req = ProcedureRequisition(requisition_id="REQ-EMPTY", procedure_text="   ")
        with self.assertRaises(ValueError):
            self.service.tag_requisition(req)

    def test_fingerprint_stability_and_batch_coverage_summary(self) -> None:
        r1 = ProcedureRequisition(
            requisition_id="REQ-A",
            procedure_text="L4-L5腰椎滑脱后路椎弓根螺钉内固定 TLIF 6.5mm",
            demand_qty=4,
            vendor_weights={"V-WEIGAO": 0.6, "V-SANYOU": 0.4},
        )
        r2 = ProcedureRequisition(
            requisition_id="REQ-B",
            procedure_text="L4-L5腰椎滑脱后路椎弓根螺钉内固定 TLIF 6.5mm",
            demand_qty=4,
            vendor_weights={"V-SANYOU": 0.4, "V-WEIGAO": 0.6},
        )
        r3 = ProcedureRequisition(
            requisition_id="REQ-C",
            procedure_text="白内障超声乳化人工晶体植入术",
        )
        self.assertEqual(r1.fingerprint(), r2.fingerprint())
        tagged_list = self.service.tag_many([r1, r2, r3])
        summary = self.service.summarize_coverage(tagged_list)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["in_domain"], 2)
        self.assertEqual(summary["out_of_domain"], 1)


if __name__ == "__main__":
    unittest.main()
