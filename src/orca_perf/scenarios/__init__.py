"""场景注册表 —— 新场景在此登记后即可被引擎/CLI 使用。"""
from __future__ import annotations

from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult
from orca_perf.scenarios.s1_launch import S1Launch
from orca_perf.scenarios.s2_load import S2Load
from orca_perf.scenarios.s3_slice import S3Slice
from orca_perf.scenarios.s4_export import S4Export
from orca_perf.scenarios.s6_dialogs import S6Dialogs
from orca_perf.scenarios.s7_long_stability import S7LongStability
from orca_perf.scenarios.s7_fps import S7Fps
from orca_perf.scenarios.s5_resource import (
    S5Idle, S5Render, S5Compute, S5Multi, S5Gradient, S5Cores)

# TODO(blackbox 接入后)：S2Load / S3Slice / S4Export 依次登记
REGISTRY: dict[str, type[Scenario]] = {
    "S1": S1Launch,
    "S2": S2Load,
    "S3": S3Slice,
    "S4": S4Export,
    "S6": S6Dialogs,
    "S7_LS": S7LongStability,
    "S7_FPS": S7Fps,
    "S5_IDLE": S5Idle,
    "S5_RENDER": S5Render,
    "S5_COMPUTE": S5Compute,
    "S5_MULTI": S5Multi,
    "S5_GRADIENT": S5Gradient,
    "S5_CORES": S5Cores,
}


def create(scenario_id: str) -> Scenario:
    cls = REGISTRY.get(scenario_id)
    if cls is None:
        raise KeyError(
            f"场景 {scenario_id} 未注册（scenarios/REGISTRY）——"
            f"已注册: {sorted(REGISTRY)}；yaml 声明与代码实现需同步"
        )
    return cls()


__all__ = ["Scenario", "ScenarioContext", "ScenarioResult", "REGISTRY", "create"]
