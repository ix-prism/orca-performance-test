# -*- coding: utf-8 -*-
"""工艺 preset 展开与入库 —— 方案 4.2「统一 preset + 哈希校验防参数漂移」。

Orca 系统 preset 是覆盖式 JSON（含 inherits 链），单文件只存差异键。
本脚本按 inherits 递归合并父档，生成展开后的完整配置（等价 GUI「导出配置」），
写进模型仓库 presets/，并打印 sha256 供 config/samples.yaml 登记。换被测版本后重跑即可重新冻结。

预设来源（二选一，默认取 settings.yaml 的被测 exe）：
  --exe <snapmaker-orca.exe>       读该包的 resources/profiles/Snapmaker
  --profiles <.../profiles/Snapmaker>  直接给 vendor 目录（例如从测试机拷回的正式版预设）

用法：
  python scripts/export_preset.py --exe D:/release/v2.4.2/Snapmaker_Orca/snapmaker-orca.exe
  python scripts/export_preset.py --profiles <dir> --name "0.12mm Fine @Snapmaker U1 (0.4 nozzle)"
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
DEFAULT = "0.20mm Standard @Snapmaker U1 (0.4 nozzle)"


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _index(process_dir: Path) -> dict[str, Path]:
    """preset 名 → 文件。name 字段可能与文件名不同，以 name 为准。"""
    idx: dict[str, Path] = {}
    for p in process_dir.glob("*.json"):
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


def slug(name: str) -> str:
    return name.replace(" ", "_").replace("@", "at").replace("(", "").replace(")", "").replace(".", "_").lower()


def vendor_dir(args) -> Path:
    if args.profiles:
        return Path(args.profiles)
    exe = args.exe
    if not exe:
        from orca_perf.config import get_settings
        exe = get_settings().exe_path
    return Path(exe).parent / "resources" / "profiles" / "Snapmaker"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default=DEFAULT)
    ap.add_argument("--exe", default=None, help="被测 snapmaker-orca.exe（读其 resources/profiles/Snapmaker）")
    ap.add_argument("--profiles", default=None, help="直接指定 profiles/Snapmaker 目录")
    ap.add_argument("--out", default=None, help="输出路径（默认 <模型仓库>/presets/process_<slug>.json）")
    args = ap.parse_args()

    vdir = vendor_dir(args)
    if not (vdir / "process").is_dir():
        raise SystemExit(f"找不到预设目录：{vdir / 'process'}")
    vendor_json = vdir.parent / "Snapmaker.json"
    vendor_version = _read(vendor_json).get("version") if vendor_json.is_file() else None

    full = expand(args.name, _index(vdir / "process"))
    if args.out:
        out = Path(args.out)
    else:
        from orca_perf.core.samples import models_root
        out = models_root() / "presets" / f"process_{slug(full.get('name') or args.name)}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(full, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    print(f"preset: {full.get('name')}")
    print(f"来源: {vdir}（Snapmaker 预设包版本 {vendor_version or '未知'}）")
    print(f"父链展开后键数: {len(full)}")
    print(f"layer_height={full.get('layer_height')} support={full.get('enable_support')} "
          f"infill={full.get('sparse_infill_density')}")
    print(f"out: {out}")
    print(f"sha256: {sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
