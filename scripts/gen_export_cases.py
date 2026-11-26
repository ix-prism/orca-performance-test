# -*- coding: utf-8 -*-
"""G-code 导出用例集登记 —— 扫描指定目录生成 config/export_cases.yaml。

每条用例记录：文件名、大小、sha256、项目来源机型（printer_model）、盘数。
sha256 用于每轮校验防样本漂移；来源机型决定打开后是否需要切机
（Snapmaker U1 原生项目免切，Bambu 等项目由 driver.ensure_printer 统一切到
Snapmaker U1 + 0.20mm Standard）。

用法：
  python scripts/gen_export_cases.py                 # 扫描默认目录并生成清单
  python scripts/gen_export_cases.py --dir <目录>
  python scripts/gen_export_cases.py --verify        # 只校验现有清单（sha256）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
import zipfile
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUT = PROJECT_ROOT / "config" / "export_cases.yaml"
DEFAULT_DIR = Path("D:/模型/gcode导出模型/Models")


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_3mf(p: Path) -> tuple[str, int]:
    """返回 (printer_model, plate 数)；解析失败返回 ("?", 0)。"""
    try:
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            plates = len([n for n in names if re.match(r"Metadata/plate_\d+\.png$", n)])
            printer = "?"
            if "Metadata/project_settings.config" in names:
                d = json.loads(z.read("Metadata/project_settings.config")
                               .decode("utf-8-sig", "replace"))
                printer = d.get("printer_model") or "?"
            return printer, plates
    except Exception:
        return "?", 0


def scan(src: Path) -> list[dict]:
    rows = []
    for i, p in enumerate(sorted(src.glob("*.3mf")), start=1):
        printer, plates = probe_3mf(p)
        rows.append({
            "id": f"GC{i:03d}",
            "file": p.name,
            "size_mb": round(p.stat().st_size / 1024 / 1024, 1),
            "sha256": sha256(p),
            "printer": printer,
            "plates": plates,
        })
    return rows


def verify(src: Path) -> int:
    if not OUT.exists():
        print(f"清单不存在: {OUT}")
        return 2
    data = yaml.safe_load(OUT.read_text(encoding="utf-8")) or {}
    cases = data.get("cases") or []
    bad = 0
    t0 = time.perf_counter()
    for c in cases:
        p = src / c["file"]
        if not p.exists():
            print(f".. {c['id']} 文件缺失: {c['file']}")
            bad += 1
            continue
        actual = sha256(p)
        if actual != c["sha256"]:
            print(f".. {c['id']} sha256 漂移: {c['file']}")
            bad += 1
    print(f"校验 {len(cases)} 项，异常 {bad} 项，用时 {time.perf_counter()-t0:.1f}s")
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(DEFAULT_DIR))
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    src = Path(args.dir)
    if not src.exists():
        print(f"目录不存在: {src}")
        return 2
    if args.verify:
        return verify(src)

    t0 = time.perf_counter()
    cases = scan(src)
    doc = {
        "source_dir": str(src.resolve()).replace("\\", "/"),
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": ("G-code 导出用例集：suite --scenario S4 --case-set export 使用；"
                 "Bambu 等项目由预置自动切到 Snapmaker U1 + 0.20mm Standard"),
        "cases": cases,
    }
    OUT.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False,
                                  default_flow_style=False, width=200),
                   encoding="utf-8")
    import collections
    dist = collections.Counter(c["printer"] for c in cases)
    print(f"生成 {OUT}: {len(cases)} 条，用时 {time.perf_counter()-t0:.1f}s")
    print("来源机型:", dict(dist))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
