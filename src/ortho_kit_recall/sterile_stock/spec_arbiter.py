"""按部位/品类物理隔离的规格基线注册表与批号两级规格裁决引擎。

设计要点（对应业务约束）：

1. 基线分桶：以 ``(解剖部位, 术式族, 材质)`` 为桶键，不同部位/品类的历史样本与
   在册批号绝不进入同一 Welford 统计，杜绝跨品类规格基线混算。
2. 小样本保护：桶内有效样本数低于 ``min_samples`` 时基线标记为不可靠，仅做软降级，
   不做 z-score 硬杀，避免误杀少见规格。
3. 两级裁决：
   - 物理硬公差 ``hard_tolerance_mm`` 是绝对毫米门，任何样本量下都生效（尺寸相差
     太大的批号不得放行挤占更合适的包）；
   - 软公差 ``soft_tolerance_mm`` 与可靠基线下的 z-score 门共同决定精排降级，
     降级而不剔除。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Mapping

from .contracts import (
    LotSpecVerdict,
    SpecAdjudication,
    SpecBaseline,
    SpecBaselineKey,
    SterileLotRecord,
)
from .welford import WelfordRunningStats


@dataclass(frozen=True)
class HistoricalSpecSample:
    """带部位/品类归属的历史规格样本，注册时按桶隔离。"""

    anatomy: str
    procedure_family: str
    material: str
    measured_spec: float

    @property
    def key(self) -> SpecBaselineKey:
        return SpecBaselineKey.from_doc(self.anatomy, self.procedure_family, self.material)


class SpecBaselineRegistry:
    """维护各部位/品类桶的历史规格样本，桶间互不污染。"""

    def __init__(self, min_samples: int) -> None:
        self.min_samples = max(1, int(min_samples))
        self._historical: dict[SpecBaselineKey, list[float]] = {}

    def register_historical(self, samples: Iterable[HistoricalSpecSample]) -> None:
        for sample in samples:
            value = float(sample.measured_spec)
            if math.isfinite(value):
                self._historical.setdefault(sample.key, []).append(value)

    def historical_for(self, key: SpecBaselineKey) -> tuple[float, ...]:
        return tuple(self._historical.get(key, ()))

    def build_baseline(
        self,
        key: SpecBaselineKey,
        lot_records: Iterable[SterileLotRecord],
    ) -> SpecBaseline:
        """仅聚合同桶历史样本 + 同 kit（同桶）在册批号，构建隔离基线。"""
        historical = self.historical_for(key)
        lot_values = tuple(float(lot.measured_spec) for lot in lot_records)

        stats = WelfordRunningStats()
        stats.extend(historical)
        stats.extend(lot_values)

        variance = stats.population_variance
        std = stats.std
        zero_variance = stats.count == 0 or std <= 1e-12
        reliable = stats.count >= self.min_samples and not zero_variance
        return SpecBaseline(
            key=key,
            historical_samples=historical,
            lot_samples=lot_values,
            sample_count=stats.count,
            mean=stats.mean,
            variance=variance,
            std=std,
            zero_variance=zero_variance,
            reliable=reliable,
        )


class SpecAdjudicator:
    """基于隔离基线对灭菌批号执行软/硬两级规格裁决，并产出精排降级因子。"""

    def __init__(
        self,
        min_samples: int = 4,
        soft_tolerance_mm: float = 2.0,
        hard_tolerance_mm: float = 6.0,
        max_spec_zscore: float = 3.2,
        rerank_penalty_weight: float = 0.18,
    ) -> None:
        self.min_samples = max(1, int(min_samples))
        self.soft_tolerance_mm = float(soft_tolerance_mm)
        self.hard_tolerance_mm = float(hard_tolerance_mm)
        self.max_spec_zscore = float(max_spec_zscore)
        self.rerank_penalty_weight = float(rerank_penalty_weight)

    def _z_score(self, value: float, baseline: SpecBaseline) -> float:
        if not baseline.reliable or baseline.std <= 1e-12:
            return 0.0
        return (float(value) - baseline.mean) / baseline.std

    def adjudicate_lot(self, lot: SterileLotRecord, target_spec: float, baseline: SpecBaseline) -> LotSpecVerdict:
        deviation = abs(float(lot.measured_spec) - float(target_spec))
        z_val = self._z_score(lot.measured_spec, baseline)
        small_sample = not baseline.reliable

        # 一级：绝对物理硬公差。任何样本量下都生效，防止大偏差批号挤占合适包。
        if deviation > self.hard_tolerance_mm:
            return LotSpecVerdict(
                lot_id=lot.lot_id,
                measured_spec=float(lot.measured_spec),
                target_spec=float(target_spec),
                abs_deviation_mm=deviation,
                z_score=z_val,
                decision="SPEC_HARD_REJECT",
                small_sample=small_sample,
                reason=(
                    f"实测规格 {lot.measured_spec:g}mm 与目标 {target_spec:g}mm 偏差 "
                    f"{deviation:g}mm 超过硬公差 {self.hard_tolerance_mm:g}mm，硬放行门拦截"
                ),
            )

        # 二级：软公差或（可靠基线下）z-score 超门 -> 精排降级而非剔除。
        soft_breach = deviation > self.soft_tolerance_mm
        z_breach = baseline.reliable and abs(z_val) > self.max_spec_zscore
        if soft_breach or z_breach:
            trigger = (
                f"偏差 {deviation:g}mm 超过软公差 {self.soft_tolerance_mm:g}mm"
                if soft_breach
                else f"标准化偏差 |z|={abs(z_val):.2f} 超过阈值 {self.max_spec_zscore:g}"
            )
            return LotSpecVerdict(
                lot_id=lot.lot_id,
                measured_spec=float(lot.measured_spec),
                target_spec=float(target_spec),
                abs_deviation_mm=deviation,
                z_score=z_val,
                decision="SPEC_SOFT_PENALTY",
                small_sample=small_sample,
                reason=f"{trigger}，保留放行但在精排阶段降级"
                + ("（小样本基线，不做硬杀）" if small_sample else ""),
            )

        return LotSpecVerdict(
            lot_id=lot.lot_id,
            measured_spec=float(lot.measured_spec),
            target_spec=float(target_spec),
            abs_deviation_mm=deviation,
            z_score=z_val,
            decision="RELEASE",
            small_sample=small_sample,
            reason=(
                f"偏差 {deviation:g}mm 在软公差 {self.soft_tolerance_mm:g}mm 内，正常放行"
                + ("（小样本基线）" if small_sample else "")
            ),
        )

    def adjudicate_kit(
        self,
        kit_id: str,
        target_spec: float,
        baseline: SpecBaseline,
        lot_records: Iterable[SterileLotRecord],
    ) -> SpecAdjudication:
        small_sample = not baseline.reliable
        released: list[LotSpecVerdict] = []
        soft: list[LotSpecVerdict] = []
        hard: list[LotSpecVerdict] = []

        for lot in lot_records:
            verdict = self.adjudicate_lot(lot, target_spec, baseline)
            if verdict.decision == "SPEC_HARD_REJECT":
                hard.append(verdict)
            elif verdict.decision == "SPEC_SOFT_PENALTY":
                soft.append(verdict)
                released.append(verdict)
            else:
                released.append(verdict)

        # 精排降级因子：仅当存在软降级批号时才惩罚；软降级占比越高、平均偏差越大，
        # 惩罚越强。硬杀批号不计入容量，紧密批号不扣分。
        penalty = 0.0
        if soft:
            soft_ratio = len(soft) / len(released)
            mean_dev = sum(v.abs_deviation_mm for v in soft) / len(soft)
            scale = max(self.soft_tolerance_mm, 1e-9)
            penalty = self.rerank_penalty_weight * (
                0.6 * soft_ratio + 0.4 * min(1.0, mean_dev / scale)
            )
            if small_sample:
                # 小样本下统计不确定，降级力度收敛，避免误伤少见规格。
                penalty *= 0.5

        return SpecAdjudication(
            kit_id=kit_id,
            target_spec_mm=float(target_spec),
            baseline=baseline,
            small_sample=small_sample,
            hard_rejected_lots=tuple(hard),
            soft_penalized_lots=tuple(soft),
            released_lots=tuple(released),
            rerank_penalty=round(penalty, 8),
        )


def baseline_key_for_kit(
    kit_docs: Mapping[str, object],
    kit_id: str,
    fallback: SpecBaselineKey,
) -> SpecBaselineKey:
    """从目录文档解析桶键；文档缺失时回退到调用方给出的术式桶。"""
    doc = kit_docs.get(kit_id)
    if doc is None:
        return fallback
    return SpecBaselineKey.from_doc(
        anatomy=getattr(doc, "anatomy", fallback.anatomy),
        procedure_family=getattr(doc, "procedure_family", fallback.procedure_family),
        material=getattr(doc, "material", fallback.material),
    )
