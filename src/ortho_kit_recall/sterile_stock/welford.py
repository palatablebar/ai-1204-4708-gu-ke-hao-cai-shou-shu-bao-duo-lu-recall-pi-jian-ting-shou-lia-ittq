"""Welford 在线均值/方差数值稳健累加器（规避大偏移量灾难性相消与零方差除零）。"""

from __future__ import annotations

import math
from typing import Iterable

from .contracts import SpecZScoreSummary


class WelfordRunningStats:
    """Welford 在线均值与方差累加器：规避大偏移量灾难性相消与零方差除零。"""

    def __init__(self) -> None:
        self.count: int = 0
        self.mean: float = 0.0
        self._m2: float = 0.0

    def update(self, value: float) -> None:
        x = float(value)
        if not math.isfinite(x):
            return
        self.count += 1
        delta = x - self.mean
        self.mean += delta / self.count
        delta2 = x - self.mean
        self._m2 += delta * delta2

    def extend(self, values: Iterable[float]) -> None:
        for val in values:
            self.update(val)

    @property
    def population_variance(self) -> float:
        if self.count < 2:
            return 0.0
        return max(0.0, self._m2 / self.count)

    @property
    def sample_variance(self) -> float:
        if self.count < 2:
            return 0.0
        return max(0.0, self._m2 / (self.count - 1))

    @property
    def std(self) -> float:
        return math.sqrt(self.population_variance)

    def standardize(self, target_value: float, max_abs_z: float = 3.2) -> SpecZScoreSummary:
        var = self.population_variance
        sigma = math.sqrt(var)
        if self.count == 0 or sigma <= 1e-12:
            return SpecZScoreSummary(
                sample_count=self.count,
                mean=self.mean,
                variance=0.0,
                std=0.0,
                z_score=0.0,
                zero_variance=True,
                within_tolerance=True,
            )
        z_val = (float(target_value) - self.mean) / sigma
        return SpecZScoreSummary(
            sample_count=self.count,
            mean=self.mean,
            variance=var,
            std=sigma,
            z_score=z_val,
            zero_variance=False,
            within_tolerance=abs(z_val) <= max_abs_z,
        )
