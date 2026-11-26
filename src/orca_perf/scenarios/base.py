"""场景协议 —— 新增场景只写一个类，引擎与平台负责其余一切。

扩展方式（对应方案后续 mac/linux 与更多使用场景）：
1. config/scenarios.yaml 声明场景与四要素（强制）；
2. 新建 scenarios/xxx.py 继承 Scenario，实现 execute()；
3. 在 scenarios/__init__.py 的 REGISTRY 注册——CLI/试采/引擎即刻可用。

引擎保证（不随场景变化）：
- 每轮执行前自检（通过也留痕入 meta，供漂移对比）；
- 冷态经 sysplat 真实准备，无法自动完成则拒绝执行（不产生假 cold 数据）；
- 指纹漂移检测并记录；
- run_id 本地持久化与幂等同步标记。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from orca_perf.constants import FourElements

if TYPE_CHECKING:  # 避免循环导入
    from orca_perf.core.storage import RunStore


@dataclass
class ScenarioContext:
    """引擎注入给场景的执行上下文。"""

    store: "RunStore"
    settings: object                     # Settings（避免循环导入用 object）
    four_elements: FourElements
    params: dict = field(default_factory=dict)   # CLI/试采传入的场景参数


class Scenario(ABC):
    """场景接口：execute 内只做"这个场景特有的动作与计时"。"""

    scenario_id: str = ""

    @abstractmethod
    def execute(self, ctx: ScenarioContext) -> "ScenarioResult":
        """执行一次测量。四要素计时写 ctx.store（TimingEvent），返回结果。"""


@dataclass
class ScenarioResult:
    ok: bool
    duration_ms: float | None = None
    failure: str = ""
    metrics: dict = field(default_factory=dict)
    pid: int | None = None               # 供引擎在 finally 清理进程
