"""S1 规范启动口径：日志锚点时间戳 − 进程 StartTime。"""
from __future__ import annotations

from datetime import datetime

from orca_perf.parser.logparse import startup_milestones


def test_startup_milestones(tmp_path):
    t0 = datetime(2026, 12, 1, 10, 0, 0)
    lines = [
        "[warning]\t2026-12-01 10:00:00.500000[Thread 0x1]:Snapmaker Orca Version Information",
        "[warning]\t2026-12-01 10:00:02.000000[Thread 0x1]:[StartupProfile] phase=GUI_App::on_init_inner step=load_presets step_ms=1383.0 total_ms=1500.0",
        "[info]\t2026-12-01 10:00:04.596000[Thread 0x1]:main frame firstly shown",
        "[warning]\t2026-12-01 10:00:05.100000[Thread 0x1]:[StartupProfile] phase=GUI_App::on_init_inner end total_ms=5152.0",
        "[info]\t2026-12-01 10:00:05.888000[Thread 0x1]:finished post_init",
    ]
    log = tmp_path / "2026-12-01-10-00-00.log.0"
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ms = startup_milestones(log, t0.timestamp())
    assert ms["t_show_ms"] == 4596.0 and ms["t_ready_ms"] == 5888.0
    ph = ms["profile"]["GUI_App::on_init_inner"]
    assert ph["load_presets"] == 1383.0 and ph["total_ms"] == 5152.0


def test_missing_anchor_keys_absent(tmp_path):
    log = tmp_path / "a.log.0"
    log.write_text("[warning]\t2026-12-01 10:00:00.500000[Thread 0x1]:hello\n", encoding="utf-8")
    ms = startup_milestones(log, datetime(2026, 12, 1, 10, 0, 0).timestamp())
    assert "t_show_ms" not in ms and "t_ready_ms" not in ms
