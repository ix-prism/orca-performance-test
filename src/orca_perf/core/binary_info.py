"""纯黑盒被测包身份识别（不依赖 orca-test-bridge / 插桩包）。

读取发行包/便携包的 Windows PE 文件版本，并计算 exe + Snapmaker_Orca.dll
内容哈希前 12 位作为 build_id，防止相同版本号的不同构建混入同一基线。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

_BUILD_ID_CACHE: dict[tuple, str] = {}


def _file_version(exe_path: str | Path) -> str | None:
    try:
        import win32api  # pywin32（pywinauto 依赖）
        info = win32api.GetFileVersionInfo(str(exe_path), "\\")
        ms, ls = info["FileVersionMS"], info["FileVersionLS"]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:
        return None


def build_id(exe_path: str | Path) -> str | None:
    """构建身份：exe + 主 DLL（Snapmaker_Orca.dll）内容哈希前 12 位。"""
    exe = Path(exe_path)
    files = [exe] + [f for f in (exe.parent / "Snapmaker_Orca.dll",) if f.exists()]
    try:
        key = tuple((str(f), f.stat().st_size, f.stat().st_mtime_ns) for f in files)
    except OSError:
        return None
    if key in _BUILD_ID_CACHE:
        return _BUILD_ID_CACHE[key]
    h = hashlib.sha256()
    for f in files:
        with open(f, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    _BUILD_ID_CACHE[key] = h.hexdigest()[:12]
    return _BUILD_ID_CACHE[key]


def exe_build_info(exe_path: str | Path) -> dict:
    """写入 meta.orca_version：纯黑盒读取 exe 文件版本、build_id、渠道与安装方式。"""
    exe = Path(exe_path)
    try:
        from orca_perf.config import get_settings
        o = get_settings().raw.get("orca", {})
        channel, install = o.get("channel") or "", o.get("install_method") or ""
    except Exception:
        channel = install = ""
    return {
        "version": _file_version(exe),
        "instrumented": False,
        "flavor": "release",
        "build_id": build_id(exe),
        "channel": channel,
        "install_method": install,
        "exe": str(exe),
    }
