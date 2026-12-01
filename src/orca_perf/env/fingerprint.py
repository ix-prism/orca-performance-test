"""环境指纹采集与漂移检测 —— 方案 3.3 / 术语表"环境指纹"。

平台差异（内存频率、GPU 驱动、磁盘型号）经 sysplat 适配器采集；
漂移检测：采集结果与 devices.yaml 登记比对，任一项变化即告警
（方案 3.3：受影响基线作废重测）。
"""
from __future__ import annotations

import hashlib
import json
import platform
from dataclasses import asdict, dataclass, field

from orca_perf.sysplat import get as get_adapter


@dataclass
class Fingerprint:
    hostname: str
    os: str
    cpu: str
    ram_total_gb: float
    memory_speed_mt_s: int | None      # 实际运行值（非标称）
    disk_model: str
    gpu: list = field(default_factory=list)
    os_build: str = ""                 # 补丁级别（CurrentBuild.UBR + DisplayVersion），方案 3.3

    def fingerprint_id(self) -> str:
        """指纹哈希：任一项变化即视为环境变化。"""
        blob = json.dumps(asdict(self), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def collect() -> Fingerprint:
    import psutil

    extra = get_adapter().collect_extra_fingerprint()
    return Fingerprint(
        hostname=platform.node(),
        os=platform.platform(),
        # 优先平台适配器采集的营销名（Win32_Processor.Name 等），
        # 拿不到时退回 platform.processor() 的 Family/Model 形式
        cpu=extra.get("cpu_name") or platform.processor() or platform.machine(),
        ram_total_gb=round(psutil.virtual_memory().total / 1024**3, 1),
        memory_speed_mt_s=extra.get("memory_speed_mt_s"),
        disk_model=extra.get("disk_model", "unknown"),
        gpu=extra.get("gpu", []),
        os_build=extra.get("os_build", ""),
    )


def collect_environment() -> dict:
    """受控环境项（分辨率 / 缩放 / 刷新率 / 电源计划）：入档，不进指纹 ID。"""
    try:
        from orca_perf.sysplat import windows as _w
        import platform as _p
        return _w.collect_environment() if _p.system() == "Windows" else {}
    except Exception as e:
        return {"error": str(e)[:120]}


def _tokens(s: str) -> set[str]:
    """归一化为 token 集合：小写、按非字母数字切分（忽略括号/逗号等表述差异）。"""
    import re
    return set(re.findall(r"[a-z0-9]+", s.lower()))


def check_drift(fp: Fingerprint, devices: list[dict]) -> list[str]:
    """与 devices.yaml 登记比对，返回漂移项列表（空 = 一致）。

    比对口径：hostname 定位登记条目；CPU/GPU/磁盘用 token 集合包含
    （登记 tokens ⊆ 实测 tokens，允许表述差异）；内存容量容忍 ±1GB
    （硬件保留导致 32GB 实测 31.x 属正常）；内存频率按登记值精确比对。
    """
    entry = next((d for d in devices
                  if d.get("hostname", "").lower() == fp.hostname.lower()), None)
    if entry is None:
        return [f"本机 {fp.hostname} 未在 devices.yaml 登记（指纹只记录不比对）"]

    drift: list[str] = []

    def _subset(expected: str, actual: str, label: str) -> None:
        et, at = _tokens(expected), _tokens(actual)
        if et and not et.issubset(at):
            drift.append(f"{label}: 登记 '{expected}' 与实测 '{actual}' 不符")

    _subset(str(entry.get("cpu", "")), fp.cpu, "CPU")
    if abs(float(entry.get("ram_gb", 0)) - fp.ram_total_gb) > 1.0:
        drift.append(f"内存容量: 登记 {entry.get('ram_gb')}GB, 实测 {fp.ram_total_gb}GB")

    reg_speed = (entry.get("memory") or {}).get("speed_mt_s")
    if reg_speed and fp.memory_speed_mt_s and int(reg_speed) != fp.memory_speed_mt_s:
        drift.append(f"内存频率: 登记 {reg_speed}MT/s, 实测 {fp.memory_speed_mt_s}MT/s"
                     "（检查 XMP/EXPO 或 BIOS 变更）")

    _subset(str(entry.get("disk", "")), fp.disk_model, "磁盘")
    gpu_names = " ".join(g.get("Name", "") for g in fp.gpu)
    _subset(str(entry.get("gpu", "")), gpu_names, "GPU")

    return drift
