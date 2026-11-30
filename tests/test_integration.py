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
def engine(tmp_path: Path, monkeypatch) -> Engine:
    from orca_perf.core import datadir as dd

    eng = Engine(device_id="it", operator="pytest", data_root=tmp_path)
    # 黄金 datadir 指向临时目录（monkeypatch 结束后还原全局 settings）
    golden = tmp_path / "golden"
    dd.write_conf(golden, dd.golden_conf())
    monkeypatch.setitem(eng.s.raw["orca"], "golden_datadir", str(golden))
    monkeypatch.setitem(eng.s.raw["orca"], "run_datadir_root", str(tmp_path / "datadirs"))
    return eng


def _load(tmp_path: Path, run_id: str, name: str) -> dict:
    return json.loads((tmp_path / "runs" / run_id / name).read_text(encoding="utf-8"))


def test_precheck_gate(engine, tmp_path, monkeypatch):
    """自检闸门：任一项不过即中止本轮（数据作废），不得继续执行。"""
    from orca_perf.env import precheck as pc

    bad = pc.PrecheckReport(items=[
        pc.PrecheckItem("可用内存", False, "1.0GB (阈值 8GB)")])
    monkeypatch.setattr("orca_perf.core.engine.precheck.run",
                        lambda *a, **k: bad)
    o = engine.run_s1(CacheMode.HOT)
    assert not o.ok
    assert "环境自检未通过" in (o.failure or "")
    meta = _load(tmp_path, o.run_id, "meta.json")
    assert "FAIL" in meta["precheck_summary"]
    result = _load(tmp_path, o.run_id, "result.json")
    assert "环境自检未通过" in result.get("failure", "")


def test_cold_refusal(engine, tmp_path, monkeypatch):
    """冷态闸门：RAMMap 不可用/未提权时拒绝执行（防假 cold），meta 留痕完整。"""
    from orca_perf.env import precheck as pc

    # 隔离自检变量，专门验证冷态闸门（自检闸门由 test_precheck_gate 覆盖）
    good = pc.PrecheckReport(items=[pc.PrecheckItem("stub", True, "test")])
    monkeypatch.setattr("orca_perf.core.engine.precheck.run",
                        lambda *a, **k: good)
    monkeypatch.setattr("orca_perf.sysplat.windows.is_admin", lambda: False)
    o = engine.run_s1(CacheMode.COLD)
    assert not o.ok, "冷态准备不可用时冷测必须失败"
    meta = _load(tmp_path, o.run_id, "meta.json")
    assert meta["precheck_summary"], "自检摘要必须留痕（通过/失败均留）"
    assert meta["cold_prep"]["ok"] is False
    # 未配置→reboot_required；配置但未提权→admin_required；执行失败→rammap_*
    assert meta["cold_prep"]["method"] in {
        "reboot_required", "admin_required", "rammap_failed", "rammap_timeout"}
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


def test_missing_golden_datadir_fails_clearly(engine, tmp_path, monkeypatch):
    """黄金 datadir 缺失：本轮明确失败并留痕，不得退回用户目录继续测。"""
    from orca_perf.env import precheck as pc

    good = pc.PrecheckReport(items=[pc.PrecheckItem("stub", True, "test")])
    monkeypatch.setattr("orca_perf.core.engine.precheck.run", lambda *a, **k: good)
    monkeypatch.setitem(engine.s.raw["orca"], "golden_datadir", str(tmp_path / "missing"))
    o = engine.run_s1(CacheMode.HOT)
    assert not o.ok and "黄金 datadir 不可用" in o.failure
    assert "黄金 datadir 不可用" in _load(tmp_path, o.run_id, "result.json")["failure"]


def test_meta_records_golden_copy(engine, tmp_path, monkeypatch):
    """冷态被拒前，黄金副本已准备并写入 meta.datadir（顺序：复制 → 清缓存）。"""
    from orca_perf.env import precheck as pc

    good = pc.PrecheckReport(items=[pc.PrecheckItem("stub", True, "test")])
    monkeypatch.setattr("orca_perf.core.engine.precheck.run", lambda *a, **k: good)
    monkeypatch.setattr("orca_perf.sysplat.windows.is_admin", lambda: False)
    o = engine.run_s1(CacheMode.COLD)
    meta = _load(tmp_path, o.run_id, "meta.json")
    assert meta["datadir"]["mode"] == "golden_copy"
    assert Path(meta["datadir"]["run_copy"]).is_dir()
