"""执行引擎 —— 编排任何 Scenario（通用路径），并强制执行方案纪律。

引擎保证（与场景无关，新增场景自动获得）：
1. 每轮执行前自检，通过也把摘要留痕入 meta（供漂移对比）；不过即中止本轮；
2. 冷态经 sysplat 真实准备；无法自动完成（需重启）则拒绝执行——
   绝不把热数据标成 cold；
3. 指纹采集 + 与 devices.yaml 漂移检测并记录；
4. run_id 本地持久化、进程清理。

采样由各场景在计时窗口内自行启停（计时窗口与测量分离），
场景把采样汇总放入 ScenarioResult.metrics，引擎负责落盘。
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from orca_perf.config import get_devices, get_settings, scenario_four_elements
from orca_perf.constants import CacheMode
from orca_perf.core import coldstart, workload
from orca_perf.core.storage import RunMeta, RunResult, RunStore, TimingEvent
from orca_perf.driver import signals
from orca_perf.env import fingerprint as envfp
from orca_perf.env import precheck
from orca_perf.scenarios import ScenarioContext, create


@dataclass
class RepeatOutcome:
    run_id: str
    ok: bool
    duration_ms: float | None
    failure: str


def shuffle_group_order(groups: list) -> list:
    """随机化以整组为单位（术语表：状态漂移对策）。"""
    g = list(groups)
    random.shuffle(g)
    return g


class Engine:
    def __init__(self, device_id: str = "", operator: str = "",
                 data_root: Path | None = None):
        self.s = get_settings()
        self.device_id = device_id
        self.operator = operator
        # data_root 可注入（集成测试用临时目录），默认取 settings
        self.data_root = data_root or self.s.data_root

    # ------------------------------------------------------------- 通用执行路径
    def run_scenario(self, scenario_id: str, cache_mode: CacheMode,
                     repeat_index: int = 0, params: dict | None = None) -> RepeatOutcome:
        """执行任意已注册场景一次（纪律由引擎强制，场景只管动作与计时）。"""
        return self.run_scenario_with(create(scenario_id), cache_mode,
                                      repeat_index, params)

    def run_scenario_with(self, sc, cache_mode: CacheMode,
                          repeat_index: int = 0,
                          params: dict | None = None) -> RepeatOutcome:
        """见 _run_scenario_with；结束时释放本轮的黄金 datadir 副本（下次启动重新复制）。"""
        from orca_perf.core import datadir as _dd
        try:
            return self._run_scenario_with(sc, cache_mode, repeat_index, params)
        finally:
            _dd.clear()

    def _run_scenario_with(self, sc, cache_mode: CacheMode,
                           repeat_index: int = 0,
                           params: dict | None = None) -> RepeatOutcome:
        """唯一执行路径：接收场景实例（含 GenericTimedScenario 过渡载体）。

        纪律只有这一份实现：自检留痕、冷态闸门、指纹漂移、落盘、清理。
        """
        scenario_id = sc.scenario_id
        fe = scenario_four_elements(scenario_id)    # 四要素强制存在
        store = RunStore(self.data_root / "runs")
        fp = envfp.collect()

        # 纪律 1：自检（通过也留痕）；纪律 3：指纹漂移检测
        # 梯度等故意压内存的场景可通过 params["min_free_mem_gb"] 放宽可用内存阈值
        target_pid = (params or {}).get("pid")
        pre = precheck.run(self.s.process_names,
                           min_free_mem_gb=(params or {}).get("min_free_mem_gb"),
                           allow_pids={int(target_pid)} if target_pid else None,
                           require_foreground=(scenario_id in ("S7_FPS", "S5_RENDER")))
        drift = envfp.check_drift(fp, get_devices())
        meta = RunMeta(store.run_id, scenario_id,
                       (params or {}).get("sample"), cache_mode.value, repeat_index,
                       fp.hostname, fp.fingerprint_id(), fp.__dict__,
                       device_id=self.device_id, operator=self.operator,
                       precheck_summary=pre.summary(), fingerprint_drift=drift)
        # 被测包身份：插桩包（orca-test-bridge）与发行包分开标注，防止基线混比
        from orca_perf.driver import bridge as _bridge
        meta.orca_version = _bridge.exe_build_info(self.s.exe_path)
        meta.environment = envfp.collect_environment()

        # 纪律 1（闸门）：自检不过即中止本轮、数据作废（方案 3.2/6.1）。
        # 只留痕不拦会把「低内存/锁屏/残留进程」下的数据混进基线。
        if not pre.passed:
            failure = f"环境自检未通过，本轮中止（数据作废）：\n{pre.summary()}"
            meta.notes = failure
            store.write_meta(meta)
            store.write_result(RunResult(failure=failure))
            return RepeatOutcome(store.run_id, False, None, failure)

        # 黄金 datadir：在冷态清缓存之前复制好（复制会把文件读进缓存，顺序反了就不是冷启动）。
        # 已有副本（cli 预置阶段先拉起了实例）则沿用。
        if self.s.datadir_mode == "golden_copy":
            from orca_perf.core import datadir as _dd
            try:
                dd = _dd.current() or _dd.arm(_dd.prepare_run_copy(self.s.golden_datadir, self.s.run_datadir_root))
            except Exception as exc:
                failure = f"黄金 datadir 不可用，本轮中止：{exc}"
                meta.notes = failure
                store.write_meta(meta)
                store.write_result(RunResult(failure=failure))
                return RepeatOutcome(store.run_id, False, None, failure)
            meta.datadir = {"mode": "golden_copy", "golden": str(self.s.golden_datadir), "run_copy": str(dd)}
        else:
            meta.datadir = {"mode": "user", "path": str(self.s.datadir)}

        # 纪律 2：冷态真实准备（顺序铁律前段——带样本场景的副本+校验自备后调用）
        if cache_mode == CacheMode.COLD:
            rec = coldstart.cold_prep(
                settle_s=self.s.cold.get("settle_s", 30),
                rammap_exe=self.s.cold.get("rammap_exe", ""))
            meta.cold_prep = rec
            if not rec.get("ok"):
                failure = (f"冷态准备不可自动完成，拒绝执行（防假 cold）："
                           f"{rec.get('hint', '')}")
                meta.notes = failure
                store.write_meta(meta)
                store.write_result(RunResult(failure=failure))
                return RepeatOutcome(store.run_id, False, None, failure)

        store.write_meta(meta)
        ctx = ScenarioContext(store=store, settings=self.s, four_elements=fe,
                              params=params or {})
        res = sc.execute(ctx)
        # 场景在 finally 中产生的延迟指标（如采样汇总）合并进结果
        late = ctx.params.pop("_late_metrics", {})
        if late:
            res.metrics.update(late)
        if res.ok:
            store.write_result(RunResult(duration_ms=res.duration_ms,
                                         metrics=res.metrics))
            outcome = RepeatOutcome(store.run_id, True, res.duration_ms, "")
        else:
            store.write_result(RunResult(failure=res.failure, metrics=res.metrics))
            outcome = RepeatOutcome(store.run_id, False, None, res.failure)

        if res.pid is not None:
            from orca_perf.driver import app as dapp
            try:
                dapp.quit_orca(res.pid)
            except Exception:
                pass
        return outcome

    # ------------------------------------------------------------- 便捷入口
    def run_s1(self, cache_mode: CacheMode, with_file: Path | None = None,
               repeat_index: int = 0,
               min_free_mem_gb: float | None = None) -> RepeatOutcome:
        params: dict = {"with_file": with_file}
        if min_free_mem_gb is not None:
            params["min_free_mem_gb"] = min_free_mem_gb
        if with_file:
            params["sample"] = with_file.stem
        return self.run_scenario("S1", cache_mode, repeat_index, params)

    # ------------------------------------------- S2–S4 通用计时（blackbox 接入后）
    def run_timed(self, scenario_id: str, sample_id: str, cache_mode: CacheMode,
                  action: Callable[[int], float], pid: int,
                  end_names: list[str] | None = None,
                  repeat_index: int = 0,
                  artifact: Path | None = None,
                  prev_artifact_mtime: float | None = None,
                  params: dict | None = None) -> RepeatOutcome:
        """S2–S4 过渡入口：包装为 GenericTimedScenario 走唯一执行路径。

        四要素执行校验：end_names 缺省取 yaml 声明，且必须能在
        signals.WAITERS 注册表解析到实现（未实现即拒绝执行）。
        blackbox/本地探测选择器就绪后，S2/S3/S4 应各自成为独立 Scenario。
        """
        fe = scenario_four_elements(scenario_id)
        if end_names is None:
            end_names = list(fe.end)
        missing = [n for n in end_names if n not in signals.WAITERS]
        if missing:
            raise KeyError(
                f"场景 {scenario_id} 声明的终点信号 {missing} 尚未实现"
                f"（driver/signals.WAITERS）——接入 blackbox 观测点后启用"
            )
        from orca_perf.scenarios.generic_timed import GenericTimedScenario
        sc = GenericTimedScenario(scenario_id, action, end_names,
                                  artifact, prev_artifact_mtime)
        merged = dict(params or {})
        merged.update({"sample": sample_id, "pid": pid})
        return self.run_scenario_with(sc, cache_mode, repeat_index, merged)

    # ------------------------------------------------------- 冷组准备（组级）
    def prepare_cold_group(self, sample_path: Path,
                           expected_sha256: str | None) -> coldstart.WorkCopy:
        """顺序铁律：副本+校验 → 冷态准备 → 静置（计时开始前完成）。"""
        wc = coldstart.prep_work_copy(sample_path, self.s.workdir, expected_sha256)
        rec = coldstart.cold_prep(
            settle_s=self.s.cold.get("settle_s", 30),
            rammap_exe=self.s.cold.get("rammap_exe", ""))
        if not rec.get("ok"):
            raise coldstart.ColdPrepError(rec.get("hint", "冷态准备失败"))
        return wc


def _merge_into_result(store: RunStore, metrics: dict) -> None:
    """把附加指标合并进已有 result.json（不得覆盖计时结果）。"""
    import json
    res_path = store.dir / "result.json"
    data = (json.loads(res_path.read_text(encoding="utf-8"))
            if res_path.exists() else {})
    data.setdefault("metrics", {}).update(metrics)
    res_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding="utf-8")
