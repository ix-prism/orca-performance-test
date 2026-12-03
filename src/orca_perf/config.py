"""配置加载与校验（config/*.yaml）。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"


def _load_yaml(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@dataclass
class Settings:
    """config/settings.yaml 的类型化视图。"""

    raw: dict = field(repr=False)

    # orca
    @property
    def exe_path(self) -> str:
        return self.raw["orca"]["exe_path"]

    @property
    def datadir(self) -> Path:
        v = self.raw["orca"]["datadir"]
        return Path(os.path.expandvars(v))

    @property
    def datadir_mode(self) -> str:
        """golden_copy（默认）：每次启动用黄金配置的新副本作 --datadir；user：沿用用户目录。"""
        return str(self.raw["orca"].get("datadir_mode", "golden_copy"))

    @property
    def golden_datadir(self) -> Path:
        p = Path(self.raw["orca"].get("golden_datadir", "data/golden/u1"))
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def run_datadir_root(self) -> Path:
        p = Path(self.raw["orca"].get("run_datadir_root", "data/cache/datadirs"))
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def process_names(self) -> list[str]:
        return self.raw["orca"]["process_names"]

    # paths
    @property
    def data_root(self) -> Path:
        p = Path(self.raw["paths"]["data_root"])
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def workdir(self) -> Path:
        p = Path(self.raw["paths"]["workdir"])
        return p if p.is_absolute() else PROJECT_ROOT / p

    # sampling / thresholds / stress / cold / ui
    @property
    def sampling(self) -> dict:
        return self.raw["sampling"]

    @property
    def thresholds(self) -> dict:
        return self.raw["thresholds"]

    @property
    def sample_sizes(self) -> dict:
        return self.raw["sample_sizes"]

    @property
    def stress(self) -> dict:
        return self.raw["stress"]

    @property
    def cold(self) -> dict:
        return self.raw["cold"]

    @property
    def ui(self) -> dict:
        return self.raw["ui"]


class ConfigError(Exception):
    """配置缺失/结构错误——在加载期而非运行深处报错（P2-11）。"""


_SETTINGS_REQUIRED = [
    ("orca", ["exe_path", "process_names", "datadir"]),
    ("paths", ["data_root", "workdir"]),
    ("sampling", ["interval_s"]),
    ("thresholds", ["time", "memory", "cpu_gpu", "fps"]),
    ("sample_sizes", ["screening", "baseline_v1"]),
    ("cold", []),
    ("ui", ["selectors"]),
]

_SCENARIO_REQUIRED = ["four_elements", "name"]


def validate() -> list[str]:
    """配置结构校验，返回问题清单（空 = 通过）。CLI 启动时调用。"""
    problems: list[str] = []
    try:
        raw = _load_yaml(CONFIG_DIR / "settings.yaml")
    except FileNotFoundError:
        return ["settings.yaml 不存在"]
    for section, keys in _SETTINGS_REQUIRED:
        if section not in raw:
            problems.append(f"settings.yaml 缺少 [{section}] 节")
            continue
        for k in keys:
            if k not in raw[section]:
                problems.append(f"settings.yaml [{section}] 缺少键 '{k}'")
    try:
        scenarios = get_scenarios()
    except FileNotFoundError:
        problems.append("scenarios.yaml 不存在")
        scenarios = {}
    for sid, spec in scenarios.items():
        if "name" not in spec:
            problems.append(f"scenarios.yaml [{sid}] 缺少 'name'")
        # 四要素仅强制于计时场景；S5/S7 等父场景以 sub_scenarios 组织，豁免
        if "sub_scenarios" not in spec and "four_elements" not in spec:
            problems.append(f"scenarios.yaml [{sid}] 缺少 'four_elements'（四要素为强制字段）")
        fe = spec.get("four_elements") or {}
        if "sub_scenarios" not in spec:
            for k in ("start", "end", "evidence", "timeout_s"):
                if k not in fe:
                    problems.append(f"scenarios.yaml [{sid}] four_elements 缺少 '{k}'")
    return problems


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(_load_yaml(CONFIG_DIR / "settings.yaml"))


@lru_cache(maxsize=1)
def get_scenarios() -> dict:
    return _load_yaml(CONFIG_DIR / "scenarios.yaml")["scenarios"]


@lru_cache(maxsize=1)
def get_samples() -> dict:
    return _load_yaml(CONFIG_DIR / "samples.yaml")


@lru_cache(maxsize=1)
def get_devices() -> list[dict]:
    return _load_yaml(CONFIG_DIR / "devices.yaml")["devices"]


def scenario_four_elements(scenario_id: str):
    """取场景四要素（缺失时抛错，保证四要素为强制字段）。"""
    from orca_perf.constants import FourElements

    spec = get_scenarios()[scenario_id]
    fe = spec.get("four_elements")
    if not fe:
        raise ValueError(f"场景 {scenario_id} 缺少四要素定义（方案 5.1 强制）")
    return FourElements(
        start=fe["start"],
        end=tuple(fe["end"]),
        evidence=fe["evidence"],
        timeout_s=int(fe["timeout_s"]),
    )

def get_export_cases() -> tuple[Path, list[dict]]:
    """G-code 导出用例集（config/export_cases.yaml）：返回 (源目录, 用例列表)。

    用例字段：id/file/size_mb/sha256/printer/plates；由
    scripts/gen_export_cases.py 扫描生成，sha256 用于每轮防漂移校验。
    """
    data = _load_yaml(CONFIG_DIR / "export_cases.yaml")
    if data.get("source") == "models_repo":       # 100 例已全部入模型仓库 real/（文件名 = 用例 ID）
        from orca_perf.core.samples import models_root
        src = models_root() / "real"
    else:
        src = Path(os.path.expandvars(data.get("source_dir", "")))
    return src, list(data.get("cases") or [])


def case_path(src: Path, case: dict) -> Path:
    """用例文件：模型仓库按用例 ID 命名（`GC001.3mf`），旧的原始目录按原文件名；两种都认。"""
    by_id = Path(src) / f"{case['id']}.3mf"
    return by_id if by_id.exists() else Path(src) / case["file"]
