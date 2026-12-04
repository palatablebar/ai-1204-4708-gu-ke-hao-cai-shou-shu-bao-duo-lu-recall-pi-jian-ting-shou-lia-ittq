"""规格裁决端到端：补录改判失效、隔离基线、硬拦截挤占防护与回执裁决依据。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ortho_kit_recall.catalog_recall import KitDocument, RecallBundle, RecallChannelHit
from ortho_kit_recall.cli import OrthoKitEngine
from ortho_kit_recall.procedure_tagger import ProcedureRequisition, ProcedureTaggerService
from ortho_kit_recall.rank_harmonizer import RankHarmonizerService
from ortho_kit_recall.sterile_stock import (
    SpecAdjudication,
    SpecBaseline,
    SpecBaselineKey,
    SpecZScoreSummary,
    SterileLotRecord,
    StockClearance,
)


def _clearance(kit_id: str, adjudication: SpecAdjudication | None, qty: int = 10) -> StockClearance:
    return StockClearance(
        kit_id=kit_id,
        eligible=True,
        total_available_qty=qty,
        eligible_lots=(SterileLotRecord(f"L-{kit_id}", kit_id, "2027-06-01", qty, "A", 52.0),),
        rejected_lots=(),
        spec_summary=SpecZScoreSummary(4, 52.0, 0.01, 0.1, 0.0, False, True),
        rejection_code=None,
        rejection_reason=None,
        spec_adjudication=adjudication,
    )


def _adjudication(kit_id: str, penalty: float) -> SpecAdjudication:
    key = SpecBaselineKey.from_doc("hip", "arthroplasty", "titanium")
    baseline = SpecBaseline(key, (), (52.0,), 1, 52.0, 0.0, 0.0, True, False)
    return SpecAdjudication(
        kit_id=kit_id,
        target_spec_mm=52.0,
        baseline=baseline,
        small_sample=True,
        hard_rejected_lots=(),
        soft_penalized_lots=(),
        released_lots=(),
        rerank_penalty=penalty,
    )


class TestSpecRerankChangesOrder(unittest.TestCase):
    def test_spec_penalty_demotes_otherwise_identical_candidate(self) -> None:
        """两个候选检索分相同，仅规格降级不同，精排序应让规格更合适的包排在前面。"""
        docs = {
            "KIT-FIT": KitDocument("KIT-FIT", "贴合髋包", "hip", "arthroplasty", "titanium", "V-AKMED", "L1", ("髋",), (1.0,)),
            "KIT-LOOSE": KitDocument("KIT-LOOSE", "偏差髋包", "hip", "arthroplasty", "titanium", "V-CHUNLI", "L2", ("髋",), (1.0,)),
        }
        tagged = ProcedureTaggerService().tag_requisition(
            ProcedureRequisition(requisition_id="REQ-SPEC", procedure_text="全髋关节置换 钛合金")
        )
        lex = (
            RecallChannelHit("KIT-FIT", "bm25", 5.0, 1),
            RecallChannelHit("KIT-LOOSE", "bm25", 5.0, 1),
        )
        vec = (
            RecallChannelHit("KIT-FIT", "vector", 0.9, 1),
            RecallChannelHit("KIT-LOOSE", "vector", 0.9, 1),
        )
        bundle = RecallBundle("REQ-SPEC", lex, vec, docs, 0.9, 1.0)
        clearances = {
            "KIT-FIT": _clearance("KIT-FIT", _adjudication("KIT-FIT", 0.0)),
            "KIT-LOOSE": _clearance("KIT-LOOSE", _adjudication("KIT-LOOSE", 0.15)),
        }
        service = RankHarmonizerService()
        ranking = service.harmonize(tagged, bundle, clearances, top_k=2)
        self.assertEqual([c.kit_id for c in ranking.ranked_kits], ["KIT-FIT", "KIT-LOOSE"])
        self.assertEqual(ranking.ranked_kits[0].spec_rerank_penalty, 0.0)
        self.assertGreater(ranking.ranked_kits[1].spec_rerank_penalty, 0.0)


class TestBackfillReAdjudication(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.engine = OrthoKitEngine(db_path=Path(self._tmp.name) / "e2e.sqlite3")

    def tearDown(self) -> None:
        self.engine.close()
        self._tmp.cleanup()

    def _base_req(self) -> dict:
        return {
            "requisition_id": "REQ-BACKFILL-001",
            "procedure_text": "右侧股骨颈骨折初次生物型全髋关节置换术 THA 钛合金柄",
            "demand_qty": 10,
            "top_k": 3,
            "vendor_weights": {"V-AKMED": 0.5, "V-CHUNLI": 0.3, "V-WEIGAO": 0.2},
            "requested_spec_mm": 52.5,
        }

    def test_backfill_same_category_samples_invalidates_old_quota_and_re_adjudicates(self) -> None:
        first = self.engine.process_requisition(self._base_req())
        self.assertEqual(first["quota_plan"]["cache_status"], "MISS")

        repeat = self.engine.process_requisition(self._base_req())
        self.assertEqual(repeat["quota_plan"]["cache_status"], "HIT")

        backfilled = self._base_req()
        backfilled["historical_structured_samples"] = [
            {"anatomy": "hip", "procedure_family": "arthroplasty", "material": "titanium", "measured_spec": 51.9},
            {"anatomy": "hip", "procedure_family": "arthroplasty", "material": "titanium", "measured_spec": 52.0},
            {"anatomy": "hip", "procedure_family": "arthroplasty", "material": "titanium", "measured_spec": 52.1},
            {"anatomy": "hip", "procedure_family": "arthroplasty", "material": "titanium", "measured_spec": 52.0},
            # 脊柱样本必须被隔离，不得进入髋部基线
            {"anatomy": "lumbar", "procedure_family": "spinal_fixation", "material": "titanium", "measured_spec": 6.5},
        ]
        re_run = self.engine.process_requisition(backfilled)

        # 指纹变化导致旧配额缓存失效并重算（不再 HIT）
        self.assertNotEqual(re_run["quota_plan"]["cache_status"], "HIT")
        adj_by_kit = {a["kit_id"]: a for a in re_run["compliance_receipt"]["spec_adjudications"]}
        ti = adj_by_kit["KIT-HIP-TI-01"]
        self.assertFalse(ti["small_sample"])
        self.assertTrue(ti["baseline"]["reliable"])
        # 髋部基线均值保持在 52mm 量级，证明 6.5mm 脊柱样本未混算
        self.assertTrue(51.0 < ti["baseline"]["mean"] < 53.0)
        self.assertNotIn(6.5, ti["baseline"]["historical_samples"])

    def test_receipt_records_spec_adjudication_basis_and_hard_blocks(self) -> None:
        result = self.engine.process_requisition(self._base_req())
        adjudications = result["compliance_receipt"]["spec_adjudications"]
        self.assertTrue(adjudications)
        # 跨部位大偏差批号（如脊柱 6.5mm vs 髋部目标 52.5mm）应被硬门拦截并留痕
        all_hard = [
            (a["kit_id"], v["lot_id"])
            for a in adjudications
            for v in a["hard_rejected_lots"]
        ]
        hard_kit_ids = {kit_id for kit_id, _ in all_hard}
        self.assertIn("KIT-SPINE-PED-01", hard_kit_ids)
        # 回执内每个裁决都带可追溯的桶基线依据
        for adj in adjudications:
            self.assertIn("bucket", adj["baseline"])
            self.assertIn("sample_count", adj["baseline"])


if __name__ == "__main__":
    unittest.main()
