"""被测包身份识别 + orca-test-bridge 交叉校验（可选）。

1. 包身份：orca-test-bridge 构建的插桩包会在 exe 旁写 ORCA_TEST_BRIDGE_PACK.json
   （orca/bridge commit、构建类型）。meta.orca_version 据此填写，并标记 instrumented=True，
   防止插桩包数据与正式发行包基线混比；无标记文件时回退读取 exe 文件版本。

2. 桥交叉校验（--bridge-check）：启动 Orca 时设置 ORCA_TEST_BRIDGE_PORT 激活进程内
   JSON-RPC，在**计时窗口之外**查询内部状态，证明 OCR/UIA 判定的终点确有其事：
     S2：对象数增加、不在加载中；
     S3：当前盘 slice_result_valid=True、不在切片中。
   计时口径不变（仍以 OCR/Win32 信号为准），桥结果只作旁证写入 metrics.bridge_check；
   旁证不成立时场景判失败（防 OCR 误判产生假数据）。
   注意：激活桥会多一个本机 HTTP 线程，正式基线建议关闭，仅在采样复核时开启。
"""
from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from pathlib import Path

MARKER_NAME = "ORCA_TEST_BRIDGE_PACK.json"
ENV_PORT = "ORCA_TEST_BRIDGE_PORT"


# ------------------------------------------------------------------ 包身份

def read_pack_marker(exe_path: str | Path) -> dict | None:
    p = Path(exe_path).parent / MARKER_NAME
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _file_version(exe_path: str | Path) -> str | None:
    try:
        import win32api  # pywin32（pywinauto 依赖）
        info = win32api.GetFileVersionInfo(str(exe_path), "\\")
        ms, ls = info["FileVersionMS"], info["FileVersionLS"]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:
        return None


def exe_build_info(exe_path: str | Path) -> dict:
    """写入 meta.orca_version：插桩包取标记文件，否则取 exe 文件版本。"""
    exe = Path(exe_path)
    marker = read_pack_marker(exe)
    if marker:
        return {
            # 报告/飞书只显示 version 字段：带 +bridge 后缀，一眼区分插桩包
            "version": f"{marker.get('orca_ref')}+bridge",
            "instrumented": True,
            "orca_commit": marker.get("orca_commit"),
            "bridge_ref": marker.get("bridge_ref"),
            "build_type": marker.get("build_type"),
            "built_at": marker.get("built_at"),
            "exe": str(exe),
        }
    return {"version": _file_version(exe), "instrumented": False, "exe": str(exe)}


# ------------------------------------------------------------------ 桥交叉校验

def enabled() -> bool:
    return bool(os.environ.get(ENV_PORT))


def enable(port: int | None = None) -> int:
    """为之后拉起的 Orca 激活桥（进程环境变量，被 Popen 继承）。返回端口。"""
    if not port:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
    os.environ[ENV_PORT] = str(port)
    return int(port)


def _get(path: str, timeout: float = 15.0) -> dict:
    port = os.environ.get(ENV_PORT)
    if not port:
        raise RuntimeError("bridge not enabled")
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"bridge HTTP {e.code} on {path}: {body[:300]}") from e


def snapshot() -> dict:
    """计时窗口外采集的状态快照；桥不可达时返回 {'error': ...}（不抛）。"""
    try:
        h = _get("/health")
        objs = _get("/objects").get("objects", [])
        plate = _get("/plate/state").get("plate", {})
        return {
            "instrumented": h.get("instrumented"),
            "build": h.get("build"),
            "loading": h.get("loading"),
            "slicing": h.get("slicing"),
            "object_count": len(objs),
            "slice_result_valid": plate.get("slice_result_valid"),
            "ready_for_export": plate.get("ready_for_export"),
            "abandoned_main_thread_tasks": h.get("abandoned_main_thread_tasks"),
        }
    except Exception as e:
        return {"error": str(e)}


def confirm_load(before: dict, after: dict) -> tuple[bool, str]:
    if "error" in after:
        return False, f"桥不可达：{after['error']}"
    if after.get("loading"):
        return False, "桥显示仍在加载中（OCR 终点早于实际完成）"
    b = before.get("object_count") if "error" not in before else None
    a = after.get("object_count") or 0
    if b is not None and a <= b:
        return False, f"桥显示对象数未增加（{b} → {a}），加载可能未生效"
    if a == 0:
        return False, "桥显示平台上没有对象"
    return True, f"对象数 {b if b is not None else '?'} → {a}"


def confirm_slice(after: dict) -> tuple[bool, str]:
    if "error" in after:
        return False, f"桥不可达：{after['error']}"
    if after.get("slicing"):
        return False, "桥显示仍在切片中（终点早于实际完成）"
    if not after.get("slice_result_valid"):
        return False, "桥显示当前盘切片结果无效"
    return True, "slice_result_valid=True"
