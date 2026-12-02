# -*- coding: utf-8 -*-
"""P0 缺陷修复回归单测（不启动 Orca）。"""
from __future__ import annotations

import time
import zipfile
from pathlib import Path

from orca_perf import cli
from orca_perf.constants import VerdictLevel
from orca_perf.driver import signals
from orca_perf.scenarios import s2_load, s7_fps
from orca_perf.stats.metrics import summarize
from orca_perf.stats.verdict import Comparison, judge


def test_wait_file_write_complete_excludes_stable_wait(tmp_path):
    """S4 终点应返回最后写入完成时刻 last_change，不含 min_stable_s 确认等待。"""
    p = tmp_path / "out.gcode"
    t_write = time.perf_counter()
    p.write_text("G1 X10 Y10 E1\n", encoding="utf-8")
    t_done = signals.wait_file_write_complete(p, timeout_s=5, min_stable_s=0.35, poll_s=0.05)
    t_now = time.perf_counter()
    # t_done 应明显早于当前时刻（至少早 ~0.3s）且接近写入时刻
    assert t_now - t_done >= 0.25
    assert t_done - t_write < 0.25


def test_s7_fps_1pct_low_uses_p99_not_p90(tmp_path):
    """1% Low FPS 必须基于 P99，不能拿 P90 冒充。"""
    p = tmp_path / "pm.csv"
    # 95 帧 10ms (100 FPS)，4 帧 20ms (50 FPS)，1 帧 100ms (10 FPS)
    vals = [10.0] * 95 + [20.0] * 4 + [100.0]
    rows = "\n".join(f"app.exe,1,{v}" for v in vals)
    p.write_text(f"Application,ProcessID,MsBetweenPresents\n{rows}\n", encoding="utf-8")
    d = s7_fps._parse_fps(p)
    assert d["p90_ms"] == 10.0
    assert d["p99_ms"] == 100.0
    assert d["fps_1pct_low"] == 10.0


def test_verdict_p90_checked_on_large_sample():
    """大样本（n > 5）P90 劣化 >15% 应判 REGRESSION，不再静默跳过。"""
    th = {"time": {"yellow_pct": 5, "red_pct": 10, "p90_retest_pct": 15}, "cv_retest": 0.10}
    base = [100.0] * 10
    cand = [100.0] * 8 + [125.0, 125.0]  # 中位数 100 无变化，P90=+25%
    v = judge(Comparison("time", summarize(base), summarize(cand)), th, n_small=5)
    assert v.level == VerdictLevel.REGRESSION
    assert any("P90" in r for r in v.reasons)


def test_s2_rejects_grace_timeout_by_default(monkeypatch, tmp_path):
    """S2 未观测到进度窗（grace_timeout）默认应判失败，防止 12s/90s 假数据入基线。"""
    from orca_perf.config import get_settings, scenario_four_elements
    from orca_perf.core.storage import RunStore
    from orca_perf.scenarios.base import ScenarioContext

    model = tmp_path / "m1.stl"
    model.write_bytes(b"solid\nendsolid\n")
    monkeypatch.setattr(
        s2_load.dapp, "load_model",
        lambda pid, m, via="import", timeout_s=600: {
            "t_start": 10.0, "t_end": 22.0,
            "evidence": "grace_timeout(无进度弹窗观测)",
            "progress_seen": False,
            "title_before": "A", "title_after": "A",
        },
    )
    ctx = ScenarioContext(
        store=RunStore(tmp_path / "runs"),
        settings=get_settings(),
        four_elements=scenario_four_elements("S2"),
        params={"pid": 123, "model": str(model)},
    )
    res = s2_load.S2Load().execute(ctx)
    assert not res.ok
    assert "grace_timeout" in res.failure


def test_effective_via_detects_project_3mf(tmp_path):
    """含 Metadata/project_settings.config 的 3MF 自动切 open_project，裸 3MF 保持 import。"""
    bare = tmp_path / "bare.3mf"
    with zipfile.ZipFile(bare, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
    assert cli._effective_via(bare, "import") == "import"

    proj = tmp_path / "proj.3mf"
    with zipfile.ZipFile(proj, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
        z.writestr("Metadata/project_settings.config", "{}")
    assert cli._effective_via(proj, "import") == "open_project"


def test_result_exportable_waiter_registered():
    """纯 Win32 控件 S3 状态型终点 result_exportable 已注册可解析。"""
    assert "result_exportable" in signals.WAITERS
    assert callable(signals.resolve_waiter("result_exportable"))


def test_label_normalization_handles_fullwidth_and_parentheses():
    """全角标点与括号后缀归一化（兼容 WinRT OCR 识别偏差与截断）。"""
    from orca_perf.driver import app as dapp

    raw = "0．20mm Standard @Snapmaker U1（0.4 nozzle）"
    assert dapp._norm_label(raw) == "0.20mmstandard@snapmakeru1(0.4nozzle)"
    assert dapp._label_key(raw) == "0.20mmstandard@snapmakeru1"
    assert dapp._label_key("0.20mm Standard @Snapmaker U1 (0.4 nozzle)") == "0.20mmstandard@snapmakeru1"


def test_s4_export_records_process_preset_from_prep(monkeypatch, tmp_path):
    """S4Export 应记录 prep.process 到 metrics.process_preset 与 effective_prep。"""
    from orca_perf.config import get_settings, scenario_four_elements
    from orca_perf.core.storage import RunStore
    from orca_perf.parser import gcode_check
    from orca_perf.scenarios import s4_export
    from orca_perf.scenarios.base import ScenarioContext

    out_dir = tmp_path / "out"
    monkeypatch.setattr(
        s4_export.dapp, "export_gcode",
        lambda pid, out_path, timeout_s=60: {"t_start": 10.0, "channel": "win32_split_button"},
    )
    monkeypatch.setattr(
        s4_export.signals, "wait_file_write_complete",
        lambda path, timeout_s=600: 11.2,
    )
    monkeypatch.setattr(
        s4_export.gcode_check, "check",
        lambda path: gcode_check.GcodeCheckResult(
            ok=True, path=path, size_mb=1.2, lines=1000,
            motion_segments=500, has_end_mark=True,
        ),
    )
    monkeypatch.setattr(
        s4_export.gcode_check, "verify_presets",
        lambda path, expect, printer_prefix="": gcode_check.PresetCheck(True, {}, [], 1),
    )
    prep = {"printer": "Snapmaker U1", "process": "0.20mm Standard @Snapmaker U1", "changed": True}
    ctx = ScenarioContext(
        store=RunStore(tmp_path / "runs"),
        settings=get_settings(),
        four_elements=scenario_four_elements("S4"),
        params={"pid": 123, "sample": "GC001", "out_dir": str(out_dir), "prep": prep},
    )
    res = s4_export.S4Export().execute(ctx)
    assert res.ok
    assert res.metrics["process_preset"] == "0.20mm Standard @Snapmaker U1"
    assert res.metrics["effective_prep"] == prep


def test_cli_allow_project_preset_and_suite_s2_no_unbound(monkeypatch, tmp_path):
    """CLI suite/run 均支持 --allow-project-preset，且 suite 跑 S2 不会因 prep 未定义报 UnboundLocalError。"""
    import argparse
    from types import SimpleNamespace
    from orca_perf.core.engine import Engine, RepeatOutcome
    from orca_perf.driver import app as dapp

    captured: list[dict] = []
    monkeypatch.setattr(cli, "_validate_config_or_exit", lambda: None)

    orig_parse = argparse.ArgumentParser.parse_args
    parsed_args = {}

    def spy_parse(self, args=None, namespace=None):
        ns = orig_parse(self, args, namespace)
        parsed_args["ns"] = ns
        return ns

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", spy_parse)
    monkeypatch.setattr(cli, "cmd_run", lambda a: 0)
    assert cli.main(["run", "--scenario", "S4", "--allow-project-preset"]) == 0
    assert parsed_args["ns"].allow_project_preset is True

    model = tmp_path / "m.stl"
    model.write_bytes(b"solid\nendsolid\n")
    monkeypatch.setattr(dapp, "launch", lambda *a, **kw: SimpleNamespace(pid=101))
    monkeypatch.setattr(dapp, "quit_orca", lambda *a, **kw: "graceful")
    # 无可交互桌面（SSH / Session 0）时真实 wait_unlocked 会按「锁屏」等满 60 分钟
    from orca_perf.driver import input_drive
    monkeypatch.setattr(input_drive, "wait_unlocked", lambda *a, **kw: True)
    monkeypatch.setattr(
        Engine, "run_scenario",
        lambda self, scen, cache, repeat_index=0, params=None: (
            captured.append(params or {}) or RepeatOutcome("r1", True, 123.0, "")
        ),
    )
    # 关键：直接调真实 cmd_suite 跑 S2，确认 prep=None 不引发 UnboundLocalError
    monkeypatch.setattr(
        "orca_perf.config.get_settings",
        lambda: SimpleNamespace(
            exe_path="orca.exe", process_names=["orca.exe"],
            data_root=tmp_path / "data",
        ),
    )
    rc = cli.main(["suite", "--scenario", "S2", "--models", str(model),
                   "--repeat", "1", "--gap", "0", "--allow-project-preset"])
    assert rc == 0
    assert parsed_args["ns"].allow_project_preset is True
    assert captured and captured[0]["prep"] is None
    assert captured[0]["via"] == "import"
