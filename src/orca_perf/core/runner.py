"""兼容层：历史导入路径 —— 实现已迁移至 core/engine.py（场景协议 + 引擎）。"""
from __future__ import annotations

from orca_perf.core.engine import (  # noqa: F401
    Engine,
    RepeatOutcome,
    shuffle_group_order,
)

# 历史类名兼容
ScenarioRunner = Engine
