"""core/binary_info.py 与全测试项零 bridge 依赖离线单测（不启动 Orca）。"""
from __future__ import annotations

import ast
from pathlib import Path

from orca_perf.core import binary_info

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_exe_build_info_pure_release(tmp_path: Path) -> None:
    exe = tmp_path / "snapmaker-orca.exe"
    dll = tmp_path / "Snapmaker_Orca.dll"
    exe.write_bytes(b"MZ-dummy-exe")
    dll.write_bytes(b"MZ-dummy-dll")

    info = binary_info.exe_build_info(exe)
    assert info["instrumented"] is False
    assert info["flavor"] == "release"
    assert info["build_id"] and len(info["build_id"]) == 12
    assert info["exe"] == str(exe)


def test_no_test_items_depend_on_bridge() -> None:
    """所有 S1-S7 场景、引擎与 CLI 均不得依赖 bridge 模块或 bridge 参数。"""
    src_root = REPO_ROOT / "src" / "orca_perf"
    assert not (src_root / "driver" / "bridge.py").exists()

    for py_file in sorted(src_root.rglob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "bridge" not in alias.name.lower(), f"{py_file} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                mod = (node.module or "").lower()
                assert "bridge" not in mod, f"{py_file} imports from {node.module}"
                for alias in node.names:
                    assert alias.name.lower() != "bridge", f"{py_file} imports {alias.name}"
        assert "--bridge-check" not in src, f"{py_file} still references --bridge-check"
        assert "ORCA_TEST_BRIDGE" not in src, f"{py_file} still references ORCA_TEST_BRIDGE"
        if py_file.name != "frames.py":
            assert "ORCA_PERF_TRACE" not in src, f"{py_file} still references ORCA_PERF_TRACE"
