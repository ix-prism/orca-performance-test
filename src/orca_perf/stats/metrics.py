"""统计口径 —— 术语表 1.3：中位数 / P90（最近秩）/ 均值 / 标准差 / CV。

报告值规则：以中位数为初筛判据并保留每次原值；P90 在 5 次小样本下等同
最慢单次，仅作尾延迟参考；CV 以 10% 为重测阈值。
"""
from __future__ import annotations

import math
from dataclasses import dataclass


def median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    if n == 0:
        raise ValueError("median of empty")
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2


def p90_nearest_rank(xs: list[float]) -> float:
    """最近秩法 P90：ceil(0.9*n) 位置的次序统计量。n=5 时即最慢单次。"""
    return percentile_nearest_rank(xs, 0.90)


def p95_nearest_rank(xs: list[float]) -> float:
    """最近秩法 P95：ceil(0.95*n) 位置的次序统计量。n=10 时即最慢单次。"""
    return percentile_nearest_rank(xs, 0.95)


def percentile_nearest_rank(xs: list[float], q: float) -> float:
    s = sorted(xs)
    n = len(s)
    if n == 0:
        raise ValueError("percentile of empty")
    rank = max(1, math.ceil(q * n))     # 1-based
    return s[min(n - 1, rank - 1)]


def mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def std_sample(xs: list[float]) -> float:
    """样本标准差（ddof=1）；n=1 时为 0。"""
    n = len(xs)
    if n < 2:
        return 0.0
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))


def cv(xs: list[float]) -> float:
    """变异系数 = 标准差 ÷ 均值（无量纲比例；乘 100 得百分比）。"""
    m = mean(xs)
    if m == 0:
        return 0.0
    return std_sample(xs) / abs(m)


@dataclass
class Summary:
    """一组测量的汇总（保留原值，报告层使用）。"""

    raw: list[float]
    n: int
    median: float
    p90: float
    mean: float
    std: float
    cv: float
    minimum: float
    maximum: float
    p95: float = 0.0

    @property
    def spread(self) -> float:
        return self.maximum - self.minimum

    @property
    def cv_pct(self) -> float:
        return self.cv * 100

    def unstable(self, threshold: float = 0.10) -> bool:
        """CV 超阈值（10%）→ 触发交替复测取证（而非直接作废，方案 6.4）。"""
        return self.cv > threshold


def summarize(xs: list[float]) -> Summary:
    if not xs:
        raise ValueError("summarize of empty")
    return Summary(
        raw=list(xs), n=len(xs),
        median=median(xs), p90=p90_nearest_rank(xs),
        mean=mean(xs), std=std_sample(xs), cv=cv(xs),
        minimum=min(xs), maximum=max(xs), p95=p95_nearest_rank(xs),
    )
