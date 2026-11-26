# -*- coding: utf-8 -*-
"""工艺 preset 展开与入库 —— 方案 4.2「统一 preset + 哈希校验防参数漂移」。

Orca 系统 preset 是覆盖式 JSON（含 inherits 链），单文件只存差异键。
本脚本按 inherits 递归合并父档，生成展开后的完整配置（等价 GUI「导出配置」），
并对入库文件计算 sha256 供每轮校验。换版本重跑即可重新冻结。

用法：
  python scripts/export_preset.py                        # 默认 0.20mm Standard @Snapmaker U1
  python scripts/export_preset.py --name "0.12mm Fine @Snapmaker U1 (0.4 nozzle)"
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROCESS_DIR = Path("D:/ruanjian/orca/Snapmaker_Orca/resources/profiles/Snapmaker/process")
OUT_DIR = PROJECT_ROOT / "cases" / "presets"
DEFAULT = "0.20mm Standard @Snapmaker U1 (0.4 nozzle)"


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _index() -> dict[str, Path]:
    """preset 名 → 文件。name 字段可能与文件名不同，以 name 为准。"""
    idx: dict[str, Path] = {}
    for p in PROCESS_DIR.glob("*.json"):
        try:
            nm = _read(p).get("name")
        except (json.JSONDecodeError, OSError):
            continue
        if nm:
            idx[nm] = p
    return idx


def expand(name: str, idx: dict[str, Path], seen: tuple[str, ...] = ()) -> dict:
    """递归展开 inherits 链（父在前、子覆盖）。"""
    if name not in idx:
        raise KeyError(f"未找到 preset：{name}")
    if name in seen:
        raise RuntimeError(f"preset 继承链成环：{seen + (name,)}")
    data = _read(idx[name])
    parent = data.get("inherits")
    if parent:
        merged = expand(parent, idx, seen + (name,))
        merged.update({k: v for k, v in data.items() if k != "inherits"})
        return merged
    return dict(data)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default=DEFAULT)
    ap.add_argument("--out", default=None, help="输出路径（默认 cases/presets/process_<slug>.json）")
    args = ap.parse_args()

    idx = _index()
    full = expand(args.name, idx)
    slug = (full.get("name") or args.name).replace(" ", "_").replace("@", "at") \
        .replace("(", "").replace(")", "").replace(".", "_").lower()
    out = Path(args.out) if args.out else OUT_DIR / f"process_{slug}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(full, ensure_ascii=False, indent=2, sort_keys=True),
                   encoding="utf-8")
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    print(f"preset: {full.get('name')}")
    print(f"父链展开后键数: {len(full)}")
    print(f"layer_height={full.get('layer_height')} support={full.get('enable_support')} "
          f"infill={full.get('sparse_infill_density')}")
    print(f"out: {out}")
    print(f"sha256: {sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
