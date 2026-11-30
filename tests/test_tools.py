"""env/tools.py 与非拦截自检项的离线单测（不调用 PresentMon / winget）。"""
from __future__ import annotations

from pathlib import Path

from orca_perf.env import precheck as pc
from orca_perf.env import tools


def test_presentmon_capture_args_exit_and_isolation():
    args = tools.presentmon_capture_args("pm.exe", Path("o.csv"), 15, pid=123)
    assert args[:3] == ["pm.exe", "--process_id", "123"]
    # 2.x 必须同时给 --timed 与 --terminate_after_timed，否则采完不退出
    assert "--timed" in args and "--terminate_after_timed" in args
    assert "--qpc_time" in args and "--stop_existing_session" in args
    a2 = tools.presentmon_capture_args("pm.exe", Path("o.csv"), 15, pid=123)
    s1 = args[args.index("--session_name") + 1]
    s2 = a2[a2.index("--session_name") + 1]
    assert s1 != s2 and s1.startswith("OrcaPerf_")


def test_rights_hint():
    assert tools.rights_hint({"elevated_admin": True}) == ""
    assert tools.rights_hint({"plu_in_token": True}) == ""
    assert "注销" in tools.rights_hint({"plu_member": True})
    assert "net localgroup" in tools.rights_hint({"plu_member": False})


def test_non_blocking_item_does_not_fail_report():
    r = pc.PrecheckReport(items=[pc.PrecheckItem("a", True, "ok"),
                                 pc.PrecheckItem("PresentMon", False, "未安装", blocking=False)])
    assert r.passed
    assert "（不拦截）" in r.summary()
    r.items.append(pc.PrecheckItem("b", False, "坏"))
    assert not r.passed
