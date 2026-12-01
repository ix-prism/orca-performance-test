"""版本对比的辅助统计 —— 方案 6.4（Mann-Whitney U 仅作参考）与 6.1（最小样本数核定）。

- mann_whitney_u：两组小样本（5–10）的精确双侧 p 值（枚举 U 分布，含并列按平均秩）。
  判定以阈值表为准，p 值只写进报告供评审参考。
- min_samples：n ≈ 16 × (CV ÷ 红线差)²，下限取回归初筛 n（默认 5）。
"""
from __future__ import annotations

import math
from functools import lru_cache


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


@lru_cache(maxsize=None)
def _u_counts(n1: int, n2: int) -> tuple[int, ...]:
    """无并列时 U 统计量（0..n1*n2）的组合计数分布。"""
    if n1 == 0 or n2 == 0:
        return (1,)
    a = _u_counts(n1 - 1, n2)            # 最大元素属于第 1 组：贡献 n2
    b = _u_counts(n1, n2 - 1)
    size = n1 * n2 + 1
    out = [0] * size
    for u, c in enumerate(a):
        out[u + n2] += c
    for u, c in enumerate(b):
        out[u] += c
    return tuple(out)


def mann_whitney_u(a: list[float], b: list[float]) -> dict:
    """返回 {u, p_two_sided, method}。n1,n2 ≤ 20 用精确分布，否则正态近似。"""
    n1, n2 = len(a), len(b)
    if n1 == 0 or n2 == 0:
        return {"u": None, "p_two_sided": None, "method": "n/a"}
    r = _ranks(list(a) + list(b))
    r1 = sum(r[:n1])
    u1 = r1 - n1 * (n1 + 1) / 2
    u = min(u1, n1 * n2 - u1)
    if n1 <= 20 and n2 <= 20:
        counts = _u_counts(n1, n2)
        total = sum(counts)
        tail = sum(c for k, c in enumerate(counts) if k <= math.floor(u + 1e-9))
        p = min(1.0, 2 * tail / total)
        return {"u": u, "p_two_sided": round(p, 4), "method": "exact"}
    mu = n1 * n2 / 2
    sigma = math.sqrt(n1 * n2 * (n1 + n2 + 1) / 12)
    z = (u - mu + 0.5) / sigma
    p = math.erfc(abs(z) / math.sqrt(2))
    return {"u": u, "p_two_sided": round(p, 4), "method": "normal"}


def min_samples(cv_pct: float | None, red_pct: float, floor: int = 5) -> int | None:
    """方案 6.1：n ≈ 16 × (CV ÷ 红线差)²，向上取整，不低于 floor。"""
    if cv_pct is None or red_pct <= 0:
        return None
    return max(floor, math.ceil(16 * (cv_pct / red_pct) ** 2))
