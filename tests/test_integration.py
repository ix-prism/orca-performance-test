# -*- coding: utf-8 -*-
"""集成测试 —— 把本轮复查依赖的三条冒烟固化为可重复执行（对应审查结论"编排路径无测试"）。

分级：
- test_cold_refusal / test_drift_and_meta_evidence：不启动被测程序，随时可跑；
- test_s1_end_to_end：真实拉起 Orca，默认跳过，设 ORCA_PERF_LAUNCH_IT=1 启用。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from orca_perf.constants import CacheMode
from orca_perf.core.engine import Engine


@pytest.fixture()
def engine(tmp_path: Path) -> Engine:
    return Engine(device_id="it", operator="pytest", data_root=tmp_path)


def _load(tmp_path: Path, run_id: str, name: str) -> dict:
    return json.loads((tmp_path / "runs" / run_id / name).read_text(encoding="utf-8"))


def test_cold_refusal(engine, tmp_path):
    """冷态闸门：RAMMap 未配置时拒绝执行（防假 cold），且 meta 留痕完整。

    容忍 precheck 先行失败（被测机可能有残留进程）——两种失败都不得产生
    "标记为 cold 的热数据"。
    """
    o = engine.run_s1(CacheMode.COLD)
    assert not o.ok, "未配置 RAMMap 时冷测必须失败"
    meta = _load(tmp_path, o.run_id, "meta.json")
    assert meta["precheck_summary"], "自检摘要必须留痕（通过/失败均留）"
    if "冷态" in (o.failure or ""):
        assert meta["cold_prep"]["method"] == "reboot_required"
        assert meta["cold_prep"]["ok"] is False
    result = _load(tmp_path, o.run_id, "result.json")
    assert result.get("failure"), "失败原因必须落 result"


@pytest.mark.skipif(os.environ.get("ORCA_PERF_LAUNCH_IT") != "1",
                    reason="真实拉起被测程序：设 ORCA_PERF_LAUNCH_IT=1 启用")
def test_drift_and_meta_evidence(engine, tmp_path):
    """meta 证据链：指纹、漂移检测、设备/执行人字段齐全（红线可回溯的根基）。"""
    o = engine.run_s1(CacheMode.HOT)
    meta = _load(tmp_path, o.run_id, "meta.json")
    assert meta["scenario"] == "S1"
    assert meta["fingerprint_id"] and meta["fingerprint"]["hostname"]
    assert isinstance(meta["fingerprint_drift"], list)
    assert meta["device_id"] == "it" and meta["operator"] == "pytest"
    # 无论成败（机器状态决定），纪律字段都必须在
    assert "precheck_summary" in meta


@pytest.mark.skipif(os.environ.get("ORCA_PERF_LAUNCH_IT") != "1",
                    reason="真实拉起被测程序：设 ORCA_PERF_LAUNCH_IT=1 启用")
def test_s1_end_to_end(engine, tmp_path):
    """S1 全链路：启动→双里程碑→采样→落盘→退出（修复 or 链计时 bug 的守卫）。"""
    o = engine.run_s1(CacheMode.HOT)
    assert o.ok, o.failure
    assert o.duration_ms is not None
    # 计时量级守卫：真实热启动应在 2–120 秒之间（or 链 bug 会给出天文数字）
    assert 2_000 < o.duration_ms < 120_000, f"duration 异常: {o.duration_ms}ms"
    evs = [json.loads(l) for l in
           (tmp_path / "runs" / o.run_id / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [e["name"] for e in evs] == ["start", "window_visible", "window_interactive", "end"]
    result = _load(tmp_path, o.run_id, "result.json")
    assert "sampling" in result.get("metrics", {}), "采样汇总必须合并进 result"
