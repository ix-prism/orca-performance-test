# -*- coding: utf-8 -*-
"""黄线 / 观察区 / 红线判定单元测试 —— 方案 7.2 阈值表。"""
from __future__ import annotations

from orca_perf.constants import VerdictLevel
from orca_perf.stats.metrics import summarize
from orca_perf.stats.verdict import Comparison, judge

TH = {
    "time": {"yellow_pct": 5, "red_pct": 10, "p90_retest_pct": 15},
    "memory": {"yellow_pct": 3, "red_pct": 5},
    "cpu_gpu": {"observe_from_pct": 5, "red_pct": 20},
    "fps": {"observe_from_pct": 5, "red_pct": 20},
    "cv_retest": 0.10,
}


def _cmp(metric, base, cand):
    return Comparison(metric=metric, baseline=summarize(base), candidate=summarize(cand))


def test_time_pass_on_small_delta():
    v = judge(_cmp("time", [100, 101, 99, 100, 100], [101, 102, 100, 101, 101]), TH)
    assert v.level == VerdictLevel.PASS


def test_time_yellow_5_to_10():
    v = judge(_cmp("time", [100] * 5, [106, 107, 105, 106, 106]), TH)
    assert v.level == VerdictLevel.OBSERVE


def test_time_red_over_10():
    v = judge(_cmp("time", [100] * 5, [112, 111, 113, 112, 112]), TH)
    assert v.level == VerdictLevel.REGRESSION


def test_time_p90_small_sample_triggers_retest_not_red():
    """P90 命中 >15% 在小样本下触发交替复测，不直接判回归（开发评审 P0-2）。"""
    base = [100, 101, 99, 100, 100]
    cand = [100, 101, 100, 100, 160]    # 单次偶发卡顿，中位数几乎不变
    v = judge(_cmp("time", base, cand), TH)
    assert v.level == VerdictLevel.RETEST
    assert any("P90" in r for r in v.reasons)


def test_memory_red():
    v = judge(_cmp("memory", [1000] * 5, [1060] * 5), TH)
    assert v.level == VerdictLevel.REGRESSION


def test_cpu_gpu_observation_zone():
    v = judge(_cmp("cpu_gpu", [50] * 5, [58] * 5), TH)   # +16%：观察区
    assert v.level == VerdictLevel.OBSERVE


def test_cpu_gpu_over_red_needs_corroboration():
    v = judge(_cmp("cpu_gpu", [50] * 5, [65] * 5), TH)   # +30%：仍需佐证 → RETEST
    assert v.level == VerdictLevel.RETEST


def test_fps_drop_observation():
    v = judge(_cmp("fps", [60] * 5, [52] * 5), TH)       # -13%：观察区
    assert v.level == VerdictLevel.OBSERVE
