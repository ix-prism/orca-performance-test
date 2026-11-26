"""冷态准备 —— 术语表「冷/热缓存」的固定操作顺序。

顺序铁律：预置工作副本并完成哈希校验 → 执行冷态准备 → 等待后台稳定 → 开始计时。
（若清缓存后才复制样本/算 sha256，测前准备本身就把文件读热了。）

冷态准备手段（按配置可用性自动选择）：
1. RAMMap -E 清空 standby 列表（配置 rammap_exe 后可用）；
2. 重启系统（最彻底；自动化场景返回提示码，由调度层执行重启后继续）。
"""
from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path


class ColdPrepError(RuntimeError):
    """冷态准备失败（如 RAMMap 未配置且不允许重启提示）。"""


@dataclass
class WorkCopy:
    path: Path
    sha256: str
    size_mb: float


def prep_work_copy(sample_path: Path, workdir: Path, expected_sha256: str | None = None) -> WorkCopy:
    """预置工作副本并校验（必须在冷态准备之前执行）。

    校验不过即拒测并回溯副本（方案风险表：样本漂移预警）。
    """
    workdir.mkdir(parents=True, exist_ok=True)
    dst = workdir / sample_path.name
    if dst.exists():
        dst.unlink()
    shutil.copy2(sample_path, dst)
    h = hashlib.sha256()
    with open(dst, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if expected_sha256 and digest != expected_sha256:
        raise ColdPrepError(
            f"工作副本 sha256 校验失败：{digest} != 登记 {expected_sha256}，本轮拒测"
        )
    return WorkCopy(path=dst, sha256=digest, size_mb=dst.stat().st_size / 1024 / 1024)


def cold_prep(settle_s: int = 30, rammap_exe: str = "") -> dict:
    """执行冷态准备并等待后台稳定（平台手段经 sysplat 适配）。返回准备记录（落 meta）。

    返回 dict 含 ok 字段：False 表示本平台/本配置无法自动完成（如需重启），
    由引擎判定该轮冷测不可执行——绝不把热数据标成 cold。
    """
    from orca_perf.sysplat import get as get_adapter
    adapter = get_adapter()
    if hasattr(adapter, "cold_cache_prep"):
        import inspect
        sig = inspect.signature(adapter.cold_cache_prep)
        kwargs = {"settle_s": settle_s}
        if "rammap_exe" in sig.parameters:
            kwargs["rammap_exe"] = rammap_exe
        res = adapter.cold_cache_prep(**kwargs)
        return {"method": res.method, "ok": res.ok, "hint": res.hint}
    return {"method": "unsupported", "ok": False,
            "hint": f"平台 {adapter.name} 未实现冷态准备"}


def warm_follows_cold(sample_path: Path) -> None:
    """同组先冷后热连续执行：冷测结束后立刻复测同一样本即为热缓存。"""
    # 实现为流程约束：runner 在同一 work copy 上连续执行 cold→hot
    return
