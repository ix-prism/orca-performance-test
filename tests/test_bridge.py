"""driver/bridge.py 离线单测（不启动 Orca）。"""
from __future__ import annotations

import json

from orca_perf.driver import bridge


def test_exe_build_info_reads_pack_marker(tmp_path):
    exe = tmp_path / "snapmaker-orca.exe"
    exe.write_bytes(b"")
    (tmp_path / bridge.MARKER_NAME).write_text(json.dumps({
        "instrumented": True, "orca_ref": "e8f1aa06d6", "orca_commit": "e8f1aa06d6abc",
        "bridge_ref": "9acec9525f", "build_type": "Release", "built_at": "2026-11-30T17:00:00",
    }), encoding="utf-8")
    info = bridge.exe_build_info(exe)
    assert info["instrumented"] is True
    assert info["version"] == "e8f1aa06d6+bridge"
    assert info["bridge_ref"] == "9acec9525f"


def test_exe_build_info_without_marker(tmp_path):
    exe = tmp_path / "snapmaker-orca.exe"
    exe.write_bytes(b"")
    info = bridge.exe_build_info(exe)
    assert info["instrumented"] is False
    assert info["exe"] == str(exe)


def test_confirm_load():
    assert bridge.confirm_load({"object_count": 0}, {"object_count": 1, "loading": False})[0]
    assert not bridge.confirm_load({"object_count": 1}, {"object_count": 1, "loading": False})[0]
    assert not bridge.confirm_load({"object_count": 0}, {"object_count": 1, "loading": True})[0]
    assert not bridge.confirm_load({"object_count": 0}, {"error": "conn refused"})[0]
    # 加载前快照失败时只要求加载后有对象
    assert bridge.confirm_load({"error": "x"}, {"object_count": 2, "loading": False})[0]


def test_confirm_slice():
    assert bridge.confirm_slice({"slicing": False, "slice_result_valid": True})[0]
    assert not bridge.confirm_slice({"slicing": True, "slice_result_valid": True})[0]
    assert not bridge.confirm_slice({"slicing": False, "slice_result_valid": False})[0]
    assert not bridge.confirm_slice({"error": "timeout"})[0]


def test_enable_sets_env(monkeypatch):
    monkeypatch.delenv(bridge.ENV_PORT, raising=False)
    assert not bridge.enabled()
    port = bridge.enable()
    assert bridge.enabled() and 0 < port < 65536
