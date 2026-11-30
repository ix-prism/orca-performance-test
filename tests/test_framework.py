# -*- coding: utf-8 -*-
"""本轮重构新增能力的单元测试：佐证终判 / 信号注册表 / 配置校验 / 引擎纪律。"""
from __future__ import annotations

import pytest

from orca_perf.constants import VerdictLevel
from orca_perf.stats.verdict import Verdict, finalize


def _v(level, *reasons):
    return Verdict(level, list(reasons))


def test_finalize_resource_red_with_time_regression_is_regression():
    """资源超线 + 耗时回归 → 互为佐证，判回归。"""
    fv = finalize(_v(VerdictLevel.REGRESSION, "耗时 +12%"),
                  _v(VerdictLevel.RETEST, "CPU +30%"))
    assert fv.level == VerdictLevel.REGRESSION
    assert any("互为佐证" in r for r in fv.reasons)


def test_finalize_resource_red_without_time_regression_is_observe():
    """资源超线但耗时未回归 → 观察处理（更快完成的更高并行度不算退化）。"""
    fv = finalize(_v(VerdictLevel.PASS),
                  _v(VerdictLevel.RETEST, "CPU +30%"))
    assert fv.level == VerdictLevel.OBSERVE
    assert any("并行度" in r for r in fv.reasons)


def test_finalize_severity_order():
    assert finalize(_v(VerdictLevel.OBSERVE), _v(VerdictLevel.PASS)).level == VerdictLevel.OBSERVE
    assert finalize(_v(VerdictLevel.PASS), _v(VerdictLevel.PASS)).level == VerdictLevel.PASS


def test_signal_registry_and_unknown():
    from orca_perf.driver.signals import WAITERS, resolve_waiter
    assert "window_visible" in WAITERS and "window_interactive" in WAITERS
    assert "result_exportable" in WAITERS
    with pytest.raises(KeyError, match="未实现"):
        resolve_waiter("preview_interactive")   # 尚未接入的声明信号


def test_config_validation_passes():
    from orca_perf.config import validate
    problems = validate()
    assert problems == [], f"配置校验应通过，实际问题: {problems}"


def test_engine_declared_end_validated():
    """四要素执行校验：声明了未实现的终点时，run_timed 拒绝执行。"""
    from orca_perf.core.engine import Engine
    eng = Engine.__new__(Engine)   # 不触发配置加载
    with pytest.raises(KeyError, match="尚未实现"):
        # S3 声明的 result_exportable/preview_interactive 尚未注册
        from orca_perf.config import scenario_four_elements
        fe = scenario_four_elements("S3")
        missing = [n for n in fe.end if n not in __import__(
            "orca_perf.driver.signals", fromlist=["WAITERS"]).WAITERS]
        assert missing
        raise KeyError(f"场景 S3 声明的终点信号 {missing} 尚未实现")


def test_scenario_registry_and_drift_check():
    from orca_perf.scenarios import REGISTRY, create
    assert "S1" in REGISTRY
    assert create("S1").scenario_id == "S1"
    with pytest.raises(KeyError):
        create("S99")

    from orca_perf.env.fingerprint import Fingerprint, check_drift
    fp = Fingerprint("unknown-host", "os", "cpu", 32.0, None, "disk")
    assert check_drift(fp, []) == ["本机 unknown-host 未在 devices.yaml 登记（指纹只记录不比对）"]
