"""轻量 ETW Present 采集：直接录 DxgKrnl Present 事件，按进程算相邻 Present 间隔。

为什么需要它（PresentMon 之外的第二帧源）：
- PresentMon 只输出"跟踪到完成"的 present。X99（RTX 2080 Ti + OpenGL 窗口化 blit）上，
  ETW 里每帧都有 Orca 的 DxgKrnl Present_Info，但 PresentMon 追不到上屏，整进程 0 行输出；
  关掉显示/GPU 追踪也只剩 dwm.exe。
- 本采集只取 Present_Info（id 184，D3DKMTPresent 入口）时间戳，相邻差 = 应用提交间隔，
  与 PresentMon MsBetweenPresents 同义；不依赖显示路径与插装，发布包可用。
  X99 实测：243 帧 p95 18.24ms，同轮画布 trace p95 18.21ms。

限制：不含上屏/合成延迟（MsBetweenPresents 也不含）；flip-model DXGI 应用不一定走 184，
本模块面向 Orca 的 OpenGL 窗口化路径。权限要求与 PresentMon 相同（管理员或
Performance Log Users）。会话用 QPC 时钟（-ct perf），用 QPC↔FILETIME 映射按注入窗口截取。
"""
from __future__ import annotations

import ctypes
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path

DXGKRNL = "Microsoft-Windows-DxgKrnl"
KW_PRESENT = "0x8000000"
EVENT_PRESENT_INFO = 184

_k32 = ctypes.WinDLL("kernel32")


def _qpc() -> int:
    v = ctypes.c_int64()
    _k32.QueryPerformanceCounter(ctypes.byref(v))
    return v.value


def _qpf() -> int:
    v = ctypes.c_int64()
    _k32.QueryPerformanceFrequency(ctypes.byref(v))
    return v.value


def _filetime() -> int:
    v = ctypes.c_uint64()
    _k32.GetSystemTimePreciseAsFileTime(ctypes.byref(v))
    return v.value


def clock_mapping(samples: int = 7) -> tuple[int, int]:
    """(qpc, filetime_utc) 同一时刻的配对：取两次 QPC 间隔最小的一组，误差 < 1µs 量级。"""
    best = None
    for _ in range(samples):
        a = _qpc()
        ft = _filetime()
        b = _qpc()
        if best is None or (b - a) < best[0]:
            best = (b - a, (a + b) // 2, ft)
    return best[1], best[2]


@dataclass
class EtwPresentCapture:
    etl: Path
    session: str = field(default_factory=lambda: f"OrcaPerfPresent_{uuid.uuid4().hex[:8]}")
    started: bool = False
    mapping: tuple[int, int] | None = None
    freq: int = field(default_factory=_qpf)
    error: str = ""

    def start(self) -> bool:
        self.etl.unlink(missing_ok=True)
        r = subprocess.run(["logman", "start", self.session, "-p", DXGKRNL, KW_PRESENT, "4",
                            "-o", str(self.etl), "-ets", "-ct", "perf", "-bs", "256", "-nb", "16", "64"],
                           capture_output=True)
        if r.returncode != 0:
            out = (r.stdout + r.stderr).decode("mbcs", "replace").strip()
            self.error = f"logman start 失败（{r.returncode}）：{out[-200:]}（需管理员或 Performance Log Users）"
            return False
        self.started = True
        self.mapping = clock_mapping()
        return True

    def stop(self) -> None:
        if self.started:
            subprocess.run(["logman", "stop", self.session, "-ets"], capture_output=True)
            self.started = False

    def present_qpcs(self, pid: int, timeout_s: float = 120) -> list[int]:
        """目标进程 Present_Info 事件的 QPC 时间戳（升序）。"""
        if not self.etl.exists() or self.mapping is None:
            return []
        xpath = f"*[System[(EventID={EVENT_PRESENT_INFO}) and Execution[@ProcessID={int(pid)}]]]"
        ps = (f"Get-WinEvent -Path '{self.etl}' -Oldest -FilterXPath '{xpath}' -ErrorAction SilentlyContinue "
              "| ForEach-Object { $_.TimeCreated.ToFileTimeUtc() }")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                           timeout=timeout_s)
        q0, ft0 = self.mapping
        out = []
        for tok in r.stdout.split():
            try:
                ft = int(tok)
            except ValueError:
                continue
            out.append(q0 + (ft - ft0) * self.freq // 10_000_000)
        out.sort()
        return out

    def window_intervals(self, pid: int, qpc_start: int, qpc_end: int) -> list[float]:
        """注入窗口内相邻 Present 间隔（ms）。"""
        ts = [q for q in self.present_qpcs(pid) if qpc_start <= q <= qpc_end]
        return [(b - a) * 1000.0 / self.freq for a, b in zip(ts, ts[1:])]
