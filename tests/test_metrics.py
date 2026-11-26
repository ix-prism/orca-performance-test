# -*- coding: utf-8 -*-
"""统计口径单元测试 —— 术语表 1.3（中位数 / P90 最近秩 / CV）。"""
from __future__ import annotations

import math

import pytest

from orca_perf.stats.metrics import cv, median, p90_nearest_rank, std_sample, summarize


def test_median_odd_even():
    assert median([3, 1, 2]) == 2
    assert median([4, 1, 3, 2]) == 2.5


def test_p90_nearest_rank_n5_is_max():
    """方案 6.4 关键事实：n=5 时 P90 = 最慢单次。"""
    xs = [100, 102, 98, 101, 300]
    assert p90_nearest_rank(xs) == 300
    assert p90_nearest_rank(xs) == max(xs)


def test_p90_nearest_rank_n20():
    xs = list(range(1, 21))            # 1..20，ceil(0.9*20)=18 → 第 18 个 = 18
    assert p90_nearest_rank(xs) == 18


def test_std_sample():
    assert std_sample([2.0, 4.0]) == pytest.approx(math.sqrt(2.0))
    assert std_sample([5.0]) == 0.0


def test_cv_and_unstable():
    xs = [100, 101, 99, 100, 100]      # 波动极小
    assert cv(xs) < 0.02
    ys = [100, 130, 80, 115, 90]       # 大波动
    assert cv(ys) > 0.10
    assert not summarize(xs).unstable(0.10)
    assert summarize(ys).unstable(0.10)


def test_summarize_keeps_raw():
    """报告值规则：保留每次原值。"""
    s = summarize([5.0, 6.0, 7.0])
    assert s.raw == [5.0, 6.0, 7.0]
    assert s.n == 3 and s.median == 6.0
