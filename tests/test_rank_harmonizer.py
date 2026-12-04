"""M5 异构多路融合、温度缩放校准与 OOD 未知术式拒识单元测试（含 TRAP-44 / TRAP-50）。"""

from __future__ import annotations

import unittest

from ortho_kit_recall.catalog_recall import KitDocument, RecallBundle, RecallChannelHit
from ortho_kit_recall.core import default_policy_path, load_json_file
from ortho_kit_recall.procedure_tagger import ProcedureRequisition, ProcedureTaggerService
from ortho_kit_recall.rank_harmonizer import RankHarmonizerService
from ortho_kit_recall.sterile_stock import SpecZScoreSummary, SterileLotRecord, StockClearance


def _make_clearance(kit_id: str, qty: int = 10, eligible: bool = True, code: str | None = None) -> StockClearance:
    lot = SterileLotRecord(
        lot_id=f"LOT-{kit_id}",
        kit_id=kit_id,
        sterile_expiry="2027-06-01",
        available_qty=qty,
        warehouse_zone="CSSD-A",
        measured_spec=52.0,
    )
    return StockClearance(
        kit_id=kit_id,
        eligible=eligible,
        total_available_qty=qty if eligible else 0,
        eligible_lots=(lot,) if eligible else (),
        rejected_lots=(),
        spec_summary=SpecZScoreSummary(2, 52.0, 0.0, 0.0, 0.0, True, True),
        rejection_code=code,
        rejection_reason=("停售拦截" if code == "LICENSE_BLOCKED" else None),
    )


def _sample_docs() -> dict[str, KitDocument]:
    return {
        "KIT-A": KitDocument("KIT-A", "生物全髋假体", "hip", "arthroplasty", "titanium", "V-AKMED", "L1", ("全髋",), (1.0,)),
        "KIT-B": KitDocument("KIT-B", "陶瓷全髋假体", "hip", "arthroplasty", "ceramic", "V-CHUNLI", "L2", ("陶瓷",), (1.0,)),
        "KIT-C": KitDocument("KIT-C", "翻修长柄假体", "hip", "revision_arthroplasty", "titanium", "V-WEIGAO", "L3", ("翻修",), (1.0,)),
    }


class TestRankHarmonizer(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = load_json_file(default_policy_path())
        self.service = RankHarmonizerService(policy_fusion=self.policy["fusion"])
        self.tagger = ProcedureTaggerService()

    def test_trap50_rrf_quantile_fusion_is_invariant_to_bm25_scale_amplification(self) -> None:
        """TRAP-50: 将 BM25 通道分数放大 1000 倍，RRF/分位数融合排序与得分保持完全不变。"""
        docs = _sample_docs()
        tagged = self.tagger.tag_requisition(
            ProcedureRequisition(requisition_id="REQ-SCALE", procedure_text="全髋关节置换 钛合金")
        )
        clearances = {kid: _make_clearance(kid) for kid in docs}

        base_bundle = RecallBundle(
            requisition_id="REQ-SCALE",
            lexical_hits=(
                RecallChannelHit("KIT-B", "bm25", 4.8, 1),
                RecallChannelHit("KIT-A", "bm25", 4.5, 2),
                RecallChannelHit("KIT-C", "bm25", 1.2, 3),
            ),
            vector_hits=(
                RecallChannelHit("KIT-A", "vector", 0.96, 1),
                RecallChannelHit("KIT-C", "vector", 0.72, 2),
                RecallChannelHit("KIT-B", "vector", 0.65, 3),
            ),
            candidate_docs=docs,
            max_vector_cosine=0.96,
            anatomy_overlap_ratio=1.0,
        )
        amplified_bundle = RecallBundle(
            requisition_id="REQ-SCALE",
            lexical_hits=tuple(
                RecallChannelHit(h.kit_id, h.channel, h.raw_score * 1000.0, h.rank)
                for h in base_bundle.lexical_hits
            ),
            vector_hits=base_bundle.vector_hits,
            candidate_docs=docs,
            max_vector_cosine=0.96,
            anatomy_overlap_ratio=1.0,
        )

        res_base = self.service.harmonize(tagged, base_bundle, clearances, top_k=3)
        res_amp = self.service.harmonize(tagged, amplified_bundle, clearances, top_k=3)

        self.assertEqual([c.kit_id for c in res_base.ranked_kits], [c.kit_id for c in res_amp.ranked_kits])
        self.assertEqual(res_base.ranked_kits[0].kit_id, "KIT-A")
        for c1, c2 in zip(res_base.ranked_kits, res_amp.ranked_kits):
            self.assertAlmostEqual(c1.fused_score, c2.fused_score, places=8)

    def test_trap44_temperature_scaling_strictly_lowers_ece_and_nll(self) -> None:
        """TRAP-44: 温度缩放校准降低过自信模型输出的 ECE 与 NLL。"""
        overconfident_pairs = [
            {"raw_logit": 3.5, "label": 1},
            {"raw_logit": 3.2, "label": 0},
            {"raw_logit": 2.9, "label": 1},
            {"raw_logit": 2.6, "label": 0},
            {"raw_logit": 2.2, "label": 1},
            {"raw_logit": 1.8, "label": 0},
            {"raw_logit": -2.4, "label": 0},
            {"raw_logit": -2.8, "label": 1},
            {"raw_logit": -3.1, "label": 0},
            {"raw_logit": -3.5, "label": 0},
        ]
        report = self.service.fit_calibration(overconfident_pairs)
        self.assertGreater(report.temperature, 1.2)
        self.assertLess(report.calibrated_nll, report.raw_nll)
        self.assertLess(report.calibrated_ece, report.raw_ece)

    def test_trap44_ood_unknown_procedure_triggers_explicit_abstention(self) -> None:
        """TRAP-44: 对非骨科或低余弦未知术式触发显式 OOD_REJECTED 拒识。"""
        docs = _sample_docs()
        tagged = self.tagger.tag_requisition(
            ProcedureRequisition(requisition_id="REQ-OOD", procedure_text="经导管主动脉瓣置换术 TAVR")
        )
        bundle = RecallBundle(
            requisition_id="REQ-OOD",
            lexical_hits=(),
            vector_hits=(RecallChannelHit("KIT-A", "vector", 0.12, 1),),
            candidate_docs={"KIT-A": docs["KIT-A"]},
            max_vector_cosine=0.12,
            anatomy_overlap_ratio=0.0,
        )
        res = self.service.harmonize(tagged, bundle, {"KIT-A": _make_clearance("KIT-A")}, top_k=3)
        self.assertTrue(res.ood_rejected)
        self.assertEqual(res.status_code, "OOD_REJECTED")
        self.assertEqual(res.ranked_kits, ())

    def test_low_vector_cosine_triggers_ood_rejection_even_with_tokens(self) -> None:
        docs = _sample_docs()
        tagged = self.tagger.tag_requisition(
            ProcedureRequisition(requisition_id="REQ-LOWCOS", procedure_text="全髋关节置换术")
        )
        bundle = RecallBundle(
            requisition_id="REQ-LOWCOS",
            lexical_hits=(RecallChannelHit("KIT-A", "bm25", 2.0, 1),),
            vector_hits=(RecallChannelHit("KIT-A", "vector", 0.15, 1),),
            candidate_docs={"KIT-A": docs["KIT-A"]},
            max_vector_cosine=0.15,
            anatomy_overlap_ratio=0.0,
        )
        res = self.service.harmonize(tagged, bundle, {"KIT-A": _make_clearance("KIT-A")}, top_k=3)
        self.assertEqual(res.status_code, "OOD_REJECTED")
        self.assertTrue(res.ood_rejected)

    def test_all_license_blocked_candidates_return_all_suspended_empty(self) -> None:
        docs = _sample_docs()
        tagged = self.tagger.tag_requisition(
            ProcedureRequisition(requisition_id="REQ-BLK", procedure_text="全髋关节置换术")
        )
        bundle = RecallBundle(
            requisition_id="REQ-BLK",
            lexical_hits=(RecallChannelHit("KIT-A", "bm25", 5.0, 1),),
            vector_hits=(RecallChannelHit("KIT-A", "vector", 0.92, 1),),
            candidate_docs={"KIT-A": docs["KIT-A"]},
            max_vector_cosine=0.92,
            anatomy_overlap_ratio=1.0,
        )
        clearances = {"KIT-A": _make_clearance("KIT-A", qty=0, eligible=False, code="LICENSE_BLOCKED")}
        res = self.service.harmonize(tagged, bundle, clearances, top_k=3)
        self.assertFalse(res.ood_rejected)
        self.assertEqual(res.status_code, "ALL_SUSPENDED_EMPTY")
        self.assertEqual(res.ranked_kits, ())


if __name__ == "__main__":
    unittest.main()
