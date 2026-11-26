"""用例层访问 —— 样本库（cases/，只读）与登记表（config/samples.yaml）的桥梁。

三层结构（方案 4.2）：
  登记表 config/samples.yaml   →  只读样本库 cases/  →  工作区 data/cache/work/
  （元数据：sha256/面数/盘号）     （正本，不可写）       （每轮新副本，可写）

任何执行路径取样本都必须经 resolve_sample()——保证"只读 + 校验"纪律不可绕过。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from orca_perf.config import PROJECT_ROOT, get_samples

CASES_ROOT = PROJECT_ROOT / "cases"
MODELS_ROOT = CASES_ROOT / "models"
PROJECTS_ROOT = CASES_ROOT / "projects"
PRESETS_ROOT = CASES_ROOT / "presets"


@dataclass
class SampleEntry:
    sample_id: str
    name: str
    path: Path | None
    sha256: str | None
    faces: int | None
    extra: dict


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_sample(sample_id: str) -> SampleEntry:
    """按登记表解析样本：路径存在性即时校验（sha256 校验见 verify_library）。"""
    reg = get_samples()["samples"]
    if sample_id not in reg:
        raise KeyError(f"样本 {sample_id} 未登记（config/samples.yaml）")
    entry = dict(reg[sample_id])
    raw_path = entry.pop("path", None)
    path = Path(raw_path) if raw_path else None
    if path is not None and not path.is_absolute():
        path = PROJECT_ROOT / path
    if path is not None and not path.exists():
        raise FileNotFoundError(
            f"样本 {sample_id} 登记路径不存在: {path}（放入 cases/ 并更新登记表）"
        )
    return SampleEntry(
        sample_id=sample_id,
        name=entry.get("name", ""),
        path=path,
        sha256=entry.get("sha256"),
        faces=entry.get("faces"),
        extra=entry,
    )


def verify_library() -> list[dict]:
    """逐样本完整性校验：文件在位 + sha256 与登记一致（不过即拒测依据）。"""
    results = []
    for sid in get_samples()["samples"]:
        row = {"sample": sid, "registered": True, "exists": False,
               "sha256_ok": None, "detail": ""}
        try:
            e = resolve_sample(sid)
            row["exists"] = e.path is not None
            if e.path is not None:
                if e.sha256:
                    actual = _sha256(e.path)
                    row["sha256_ok"] = actual == e.sha256
                    row["detail"] = "一致" if row["sha256_ok"] else (
                        f"漂移！实际 {actual[:12]}… != 登记 {e.sha256[:12]}…")
                else:
                    row["detail"] = "文件在位（登记表未填 sha256）"
        except (KeyError, FileNotFoundError) as ex:
            row["detail"] = str(ex)
        results.append(row)
    return results
