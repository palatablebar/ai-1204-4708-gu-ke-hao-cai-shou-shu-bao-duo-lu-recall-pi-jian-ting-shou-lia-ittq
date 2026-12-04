"""异构通道 RRF/分位数融合、温度缩放 ECE 校准与 OOD 未知术式拒识引擎。"""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from ortho_kit_recall.catalog_recall.contracts import RecallBundle, RecallChannelHit
from ortho_kit_recall.procedure_tagger.contracts import TaggedProcedure
from ortho_kit_recall.sterile_stock.contracts import StockClearance

from .contracts import CalibrationReport, HarmonizedRanking, RankedKitCandidate


def sigmoid(logit: float) -> float:
    clamped = max(-30.0, min(30.0, float(logit)))
    if clamped >= 0.0:
        z = math.exp(-clamped)
        return 1.0 / (1.0 + z)
    z = math.exp(clamped)
    return z / (1.0 + z)


def compute_ece(probabilities: Sequence[float], labels: Sequence[int], num_bins: int = 5) -> float:
    """计算期望校准误差（Expected Calibration Error）。"""
    n = len(probabilities)
    if n == 0 or n != len(labels):
        return 0.0
    bins = max(1, int(num_bins))
    ece = 0.0
    for idx in range(bins):
        low = idx / bins
        high = (idx + 1) / bins
        bucket = [
            (p, y)
            for p, y in zip(probabilities, labels)
            if ((low <= p <= high) if idx == bins - 1 else (low <= p < high))
        ]
        if not bucket:
            continue
        avg_conf = sum(p for p, _ in bucket) / len(bucket)
        avg_acc = sum(y for _, y in bucket) / len(bucket)
        ece += (len(bucket) / n) * abs(avg_conf - avg_acc)
    return ece


def compute_nll(logits: Sequence[float], labels: Sequence[int], temperature: float) -> float:
    """计算温度缩放后的平均二元交叉熵损失。"""
    n = len(logits)
    if n == 0 or n != len(labels):
        return 0.0
    temp = max(1e-4, float(temperature))
    total = 0.0
    for logit, label in zip(logits, labels):
        prob = sigmoid(logit / temp)
        prob = min(1.0 - 1e-12, max(1e-12, prob))
        total += -(label * math.log(prob) + (1 - label) * math.log(1.0 - prob))
    return total / n


class TemperatureCalibrator:
    """基于 NLL 最小化的后处理温度缩放校准器。"""

    def __init__(
        self,
        default_temperature: float = 1.65,
        min_temp: float = 0.25,
        max_temp: float = 5.0,
        num_bins: int = 5,
    ) -> None:
        self.temperature = float(default_temperature)
        self.min_temp = float(min_temp)
        self.max_temp = float(max_temp)
        self.num_bins = int(num_bins)

    def fit(self, logits: Sequence[float], labels: Sequence[int]) -> CalibrationReport:
        if not logits or len(logits) != len(labels):
            return CalibrationReport(
                temperature=self.temperature,
                raw_ece=0.0,
                calibrated_ece=0.0,
                raw_nll=0.0,
                calibrated_nll=0.0,
                sample_count=0,
            )

        best_t = 1.0
        best_nll = compute_nll(logits, labels, 1.0)
        steps = 95
        for idx in range(steps + 1):
            cand_t = self.min_temp + (self.max_temp - self.min_temp) * (idx / steps)
            loss = compute_nll(logits, labels, cand_t)
            if loss < best_nll:
                best_nll = loss
                best_t = cand_t

        # 局部细化搜索，提高校准精度
        lo = max(self.min_temp, best_t - 0.1)
        hi = min(self.max_temp, best_t + 0.1)
        for idx in range(41):
            cand_t = lo + (hi - lo) * (idx / 40)
            loss = compute_nll(logits, labels, cand_t)
            if loss < best_nll:
                best_nll = loss
                best_t = cand_t

        self.temperature = best_t
        raw_probs = [sigmoid(x) for x in logits]
        cal_probs = [sigmoid(x / best_t) for x in logits]
        return CalibrationReport(
            temperature=best_t,
            raw_ece=compute_ece(raw_probs, labels, self.num_bins),
            calibrated_ece=compute_ece(cal_probs, labels, self.num_bins),
            raw_nll=compute_nll(logits, labels, 1.0),
            calibrated_nll=best_nll,
            sample_count=len(logits),
        )

    def calibrate_logit(self, raw_logit: float) -> tuple[float, float]:
        return sigmoid(raw_logit), sigmoid(raw_logit / max(1e-4, self.temperature))


class ScaleInvariantFusionEngine:
    """对 BM25 与临床向量异构通道执行尺度不变的 RRF + 分位数融合，并叠加 OOD 拒识。"""

    def __init__(
        self,
        rrf_k: int = 60,
        rrf_weight: float = 0.6,
        quantile_weight: float = 0.4,
        ood_min_cosine: float = 0.34,
        ood_min_calibrated_prob: float = 0.42,
        ood_min_anatomy_overlap: float = 0.2,
        calibrator: TemperatureCalibrator | None = None,
    ) -> None:
        self.rrf_k = max(1, int(rrf_k))
        weight_sum = max(1e-9, float(rrf_weight) + float(quantile_weight))
        self.rrf_weight = float(rrf_weight) / weight_sum
        self.quantile_weight = float(quantile_weight) / weight_sum
        self.ood_min_cosine = float(ood_min_cosine)
        self.ood_min_calibrated_prob = float(ood_min_calibrated_prob)
        self.ood_min_anatomy_overlap = float(ood_min_anatomy_overlap)
        self.calibrator = calibrator or TemperatureCalibrator()

    @staticmethod
    def _rank_by_raw_score(hits: Iterable[RecallChannelHit]) -> dict[str, tuple[int, float]]:
        ordered = sorted(hits, key=lambda h: (-h.raw_score, h.kit_id))
        return {hit.kit_id: (rank, hit.raw_score) for rank, hit in enumerate(ordered, start=1)}

    def _channel_rrf(self, rank: int | None) -> float:
        if rank is None:
            return 0.0
        return 1.0 / (self.rrf_k + rank)

    @staticmethod
    def _channel_quantile(rank: int | None, total: int) -> float:
        if rank is None or total <= 0:
            return 0.0
        return (total - rank + 1) / total

    def fuse_and_calibrate(
        self,
        tagged: TaggedProcedure,
        recall_bundle: RecallBundle,
        clearances: dict[str, StockClearance],
        top_k: int = 3,
    ) -> HarmonizedRanking:
        filtered_out: dict[str, str] = {}
        for kit_id, clearance in clearances.items():
            if not clearance.eligible:
                filtered_out[kit_id] = clearance.rejection_reason or clearance.rejection_code or "INELIGIBLE"

        # 域外未知术式一级拒识（非骨科术式或向量最大余弦显著偏低）
        if not tagged.in_domain_orthopedics:
            ood_terms = "、".join(tagged.diagnostics.out_of_domain_terms) or "未识别骨科解剖部位与术式"
            return HarmonizedRanking(
                requisition_id=tagged.requisition_id,
                status_code="OOD_REJECTED",
                ood_rejected=True,
                rejection_reason=f"检测到非骨科或未知术式（{ood_terms}），触发 OOD 拒识保护",
                temperature=self.calibrator.temperature,
                ranked_kits=(),
                filtered_out_reasons=filtered_out,
            )

        if recall_bundle.max_vector_cosine < self.ood_min_cosine:
            return HarmonizedRanking(
                requisition_id=tagged.requisition_id,
                status_code="OOD_REJECTED",
                ood_rejected=True,
                rejection_reason=(
                    f"临床向量最高相似度 {recall_bundle.max_vector_cosine:.3f} 低于域内阈值 "
                    f"{self.ood_min_cosine:.2f}，触发 OOD 拒识"
                ),
                temperature=self.calibrator.temperature,
                ranked_kits=(),
                filtered_out_reasons=filtered_out,
            )

        eligible_ids = {cid for cid, clr in clearances.items() if clr.eligible}
        if not eligible_ids:
            all_license_blocked = bool(clearances) and all(
                clr.rejection_code == "LICENSE_BLOCKED" for clr in clearances.values()
            )
            status = "ALL_SUSPENDED_EMPTY" if all_license_blocked else "ZERO_STOCK_EMPTY"
            reason = (
                "全部候选手术包命中停售/召回令或注册证失效，无可放行耗材"
                if all_license_blocked
                else "全部候选手术包灭菌批号过期、隔离或库存不足，无可放行耗材"
            )
            return HarmonizedRanking(
                requisition_id=tagged.requisition_id,
                status_code=status,
                ood_rejected=False,
                rejection_reason=reason,
                temperature=self.calibrator.temperature,
                ranked_kits=(),
                filtered_out_reasons=filtered_out,
            )

        lex_eligible = [h for h in recall_bundle.lexical_hits if h.kit_id in eligible_ids]
        vec_eligible = [h for h in recall_bundle.vector_hits if h.kit_id in eligible_ids]
        lex_ranks = self._rank_by_raw_score(lex_eligible)
        vec_ranks = self._rank_by_raw_score(vec_eligible)

        lex_total = len(lex_ranks)
        vec_total = len(vec_ranks)
        max_rrf = (1.0 / (self.rrf_k + 1)) * 2.0

        ranked_items: list[RankedKitCandidate] = []
        for kit_id in sorted(eligible_ids):
            doc = recall_bundle.candidate_docs.get(kit_id)
            if doc is None:
                continue
            lex_info = lex_ranks.get(kit_id)
            vec_info = vec_ranks.get(kit_id)
            lex_rank = lex_info[0] if lex_info else None
            vec_rank = vec_info[0] if vec_info else None
            lex_raw = lex_info[1] if lex_info else 0.0
            vec_raw = vec_info[1] if vec_info else 0.0

            rrf_raw = self._channel_rrf(lex_rank) + self._channel_rrf(vec_rank)
            rrf_norm = rrf_raw / max_rrf if max_rrf > 0 else 0.0
            quant_avg = 0.5 * (
                self._channel_quantile(lex_rank, lex_total)
                + self._channel_quantile(vec_rank, vec_total)
            )
            anatomy_bonus = 0.08 if (tagged.anatomy != "unknown" and doc.anatomy == tagged.anatomy) else 0.0
            base_fused = self.rrf_weight * rrf_norm + self.quantile_weight * quant_avg + anatomy_bonus

            # 规格偏差两级裁决：软降级以惩罚项下调融合分，改变精排序（硬杀批号已在 M4 剔除）。
            clearance = clearances[kit_id]
            adjudication = clearance.spec_adjudication
            spec_penalty = float(adjudication.rerank_penalty) if adjudication is not None else 0.0
            spec_small_sample = bool(adjudication.small_sample) if adjudication is not None else False
            fused = max(0.0, base_fused - spec_penalty)

            # 将融合分映射为未校准适配度 logit，再由温度缩放校准
            raw_logit = (fused - 0.52) * 5.2 + (0.6 if vec_raw >= 0.7 else -0.4)
            raw_prob, cal_prob = self.calibrator.calibrate_logit(raw_logit)
            ranked_items.append(
                RankedKitCandidate(
                    kit_id=kit_id,
                    title=doc.title,
                    vendor_id=doc.vendor_id,
                    anatomy=doc.anatomy,
                    bm25_rank=lex_rank,
                    vector_rank=vec_rank,
                    bm25_raw=lex_raw,
                    vector_raw=vec_raw,
                    rrf_score=rrf_norm,
                    quantile_score=quant_avg,
                    fused_score=fused,
                    raw_fit_prob=raw_prob,
                    calibrated_prob=cal_prob,
                    available_qty=clearance.total_available_qty,
                    spec_z_score=clearance.spec_summary.z_score,
                    spec_rerank_penalty=spec_penalty,
                    spec_small_sample=spec_small_sample,
                )
            )

        ranked_items.sort(key=lambda item: (-item.fused_score, -item.calibrated_prob, item.kit_id))
        top_candidates = tuple(ranked_items[: max(1, int(top_k))])

        if not top_candidates:
            return HarmonizedRanking(
                requisition_id=tagged.requisition_id,
                status_code="ZERO_STOCK_EMPTY",
                ood_rejected=False,
                rejection_reason="合规过滤后无可用候选手术包",
                temperature=self.calibrator.temperature,
                ranked_kits=(),
                filtered_out_reasons=filtered_out,
            )

        top_prob = top_candidates[0].calibrated_prob
        if top_prob < self.ood_min_calibrated_prob and recall_bundle.anatomy_overlap_ratio < self.ood_min_anatomy_overlap:
            return HarmonizedRanking(
                requisition_id=tagged.requisition_id,
                status_code="OOD_REJECTED",
                ood_rejected=True,
                rejection_reason=(
                    f"校准后最高适配概率 {top_prob:.3f} 且解剖部位重合度 {recall_bundle.anatomy_overlap_ratio:.2f} "
                    "双双低于阈值，触发 OOD 拒识"
                ),
                temperature=self.calibrator.temperature,
                ranked_kits=(),
                filtered_out_reasons=filtered_out,
            )

        return HarmonizedRanking(
            requisition_id=tagged.requisition_id,
            status_code="OK",
            ood_rejected=False,
            rejection_reason=None,
            temperature=self.calibrator.temperature,
            ranked_kits=top_candidates,
            filtered_out_reasons=filtered_out,
        )
