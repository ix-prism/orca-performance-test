"""外部测量工具：PresentMon 的查找、自动安装、可用性探测。

- 安装：winget 包 Intel.PresentMon.Console 是 portable 包，解压到
  %LOCALAPPDATA%/Microsoft/WinGet/Packages，无需管理员。
- 采样：以真实试采结果为准（probe_presentmon）。实测 2.6 在非提升、令牌不含
  Performance Log Users 组时也能采本用户进程（受限模式：别的用户/提升进程显示 <unknown>）。
  试采失败时才用 token_capture_rights / rights_hint 给出权限方向的提示（管理员或
  Performance Log Users 组 S-1-5-32-559；刚入组需注销重新登录令牌才含该组）。
- 2.x 必须同时给 --timed 与 --terminate_after_timed 才会按时退出；每次采集用独立
  --session_name 并 --stop_existing_session，避免残留 ETW 会话冲突。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

PRESENTMON_WINGET_ID = "Intel.PresentMon.Console"
PLU_SID = "S-1-5-32-559"     # Performance Log Users
ADMIN_SID = "S-1-5-32-544"


def find_presentmon(cfg: dict | None = None) -> str | None:
    exe = os.path.expandvars((cfg or {}).get("presentmon_exe", "") or "")
    if exe and Path(exe).exists():
        return exe
    found = shutil.which("presentmon")
    if found:
        return found
    # winget 已装但当前 shell 环境块未刷新 PATH：扫包目录兜底
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    hit = next(iter(base.glob("Intel.PresentMon.Console_*/presentmon.exe")), None) if base.exists() else None
    return str(hit) if hit else None


def install_presentmon(timeout_s: int = 600) -> tuple[bool, str]:
    """winget 静默安装（portable，无需管理员）。返回 (成功, 说明)。"""
    winget = shutil.which("winget")
    if not winget:
        return False, "未找到 winget（App Installer）；请从 https://github.com/GameTechDev/PresentMon/releases 手动下载 Console 版"
    cmd = [winget, "install", "--id", PRESENTMON_WINGET_ID, "-e", "--silent",
           "--accept-source-agreements", "--accept-package-agreements"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return False, f"winget 安装超时（{timeout_s}s）"
    out = (r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace")
    exe = find_presentmon()
    if exe:
        return True, exe
    return False, f"winget 退出码 {r.returncode}：{out.strip()[-300:]}"


def token_capture_rights() -> dict:
    """当前登录令牌是否具备 ETW 采样权限（管理员已提升 / Performance Log Users）。"""
    info = {"elevated_admin": False, "plu_in_token": False, "plu_member": None}
    try:
        r = subprocess.run(["whoami", "/groups", "/fo", "csv", "/nh"], capture_output=True, timeout=15)
        text = r.stdout.decode("mbcs", "replace") if os.name == "nt" else r.stdout.decode()
        for line in text.splitlines():
            if PLU_SID in line:
                info["plu_in_token"] = True
            if ADMIN_SID in line and ("Enabled group" in line or "已启用的组" in line or "启用的组" in line):
                info["elevated_admin"] = "Group used for deny only" not in line and "仅用于拒绝" not in line
    except Exception:
        pass
    try:
        user = os.environ.get("USERNAME", "")
        r = subprocess.run(["net", "localgroup", "Performance Log Users"], capture_output=True, timeout=15)
        names = [l.strip().split("\\")[-1].lower() for l in r.stdout.decode("mbcs", "replace").splitlines()]
        info["plu_member"] = user.lower() in names if user else None
    except Exception:
        pass
    return info


def rights_hint(info: dict) -> str:
    if info.get("elevated_admin") or info.get("plu_in_token"):
        return ""
    if info.get("plu_member"):
        return "当前用户已在 Performance Log Users 组，但本次登录令牌未包含该组：注销并重新登录后生效"
    user = os.environ.get("USERNAME", "<用户>")
    return (f"无 ETW 采样权限：以管理员执行一次 net localgroup \"Performance Log Users\" {user} /add，"
            "然后注销重新登录（或改用管理员终端运行）")


def presentmon_capture_args(exe: str, out_csv: Path, seconds: float, pid: int | None = None,
                            process_name: str | None = None) -> list[str]:
    target = ["--process_id", str(pid)] if pid else (["--process_name", process_name] if process_name else [])
    return [exe, *target, "--output_file", str(out_csv), "--v1_metrics", "--qpc_time",
            "--timed", str(max(1, int(round(seconds)))), "--terminate_after_timed",
            "--session_name", f"OrcaPerf_{uuid.uuid4().hex[:8]}", "--stop_existing_session",
            "--no_console_stats"]


def probe_presentmon(exe: str, seconds: float = 2.0) -> tuple[bool, str]:
    """真实试采（全部进程，seconds 秒）：确认能按时退出、产出带 QPC 列的帧数据。"""
    out = Path(tempfile.gettempdir()) / f"orca_perf_pm_probe_{uuid.uuid4().hex[:6]}.csv"
    err = out.with_suffix(".stderr.txt")
    t0 = time.perf_counter()
    try:
        with open(err, "wb") as f:
            r = subprocess.run(presentmon_capture_args(exe, out, seconds), stdout=subprocess.DEVNULL,
                               stderr=f, timeout=seconds + 30)
        took = time.perf_counter() - t0
        if r.returncode != 0:
            # 无 ETW 权限时 2.x 立即以非零码退出（实测 X99 非提升：退出码 6、0.1s）
            return False, f"试采退出码 {r.returncode}（耗时 {took:.1f}s）"
        if not out.exists() or out.stat().st_size == 0:
            # 退出码 0 = 采样会话建立成功；空闲桌面上没有任何应用出帧时 PresentMon 不写文件，
            # 这不是失败（X99 实测：提升权限、桌面静止 → 无 CSV）。帧数据由 S7 采被测进程时验证。
            return True, f"采样权限正常（{took:.1f}s 按时退出）；试采窗口内无应用出帧（空闲桌面属正常）"
        lines = out.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        header = lines[0] if lines else ""
        if "QPCTime" not in header and "qpc" not in header.lower():
            return False, f"CSV 缺少 QPC 时间列（表头: {header[:80]}）"
        return True, f"试采 {seconds:g}s 得 {max(0, len(lines) - 1)} 帧、{took:.1f}s 退出、含 QPC 列"
    except subprocess.TimeoutExpired:
        return False, "试采未按时退出（2.x 需 --terminate_after_timed）"
    finally:
        for p in (out, err):
            try:
                p.unlink()
            except OSError:
                pass
