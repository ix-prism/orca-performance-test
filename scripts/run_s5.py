# -*- coding: utf-8 -*-
"""S5 资源占用场景执行入口。

用法：
  python scripts/run_s5.py --sub idle --duration 600
  python scripts/run_s5.py --sub render --duration 300 [--sample cases/models/M2/M2_medium.stl]
  python scripts/run_s5.py --sub compute [--sample cases/projects/M7_fullplate.3mf]
  python scripts/run_s5.py --sub multi --instances 2 [--sample ...]
  python scripts/run_s5.py --sub gradient --tiers 0,25,50,75 [--sample ...]
  python scripts/run_s5.py --sub cores --cores 4
快验提示：小样本（立方体）每档 ~5s，M7 满盘每档 ~35s。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from orca_perf.constants import CacheMode                 # noqa: E402
from orca_perf.core.engine import Engine                   # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sub", required=True,
                    choices=["idle", "render", "compute", "multi", "gradient", "cores"])
    ap.add_argument("--duration", type=float, default=None)
    ap.add_argument("--sample", default=None)
    ap.add_argument("--instances", type=int, default=2)
    ap.add_argument("--tiers", default=None, help="如 0,25,50,75")
    ap.add_argument("--cores", type=int, default=4, help="对比档：N 核 vs 全核")
    ap.add_argument("--min-free-gb", type=float, default=3.0)
    args = ap.parse_args(argv)

    sid_map = {"idle": "S5_IDLE", "render": "S5_RENDER", "compute": "S5_COMPUTE",
               "multi": "S5_MULTI", "gradient": "S5_GRADIENT", "cores": "S5_CORES"}
    params: dict = {"min_free_mem_gb": args.min_free_gb}
    if args.sample:
        sp = Path(args.sample).resolve()
        params["model"] = str(sp)          # 场景读 model
        params["sample"] = sp.stem         # 登记/聚合键用短名
    if args.sub == "idle":
        params["duration_s"] = args.duration or 600
    elif args.sub == "render":
        params["duration_s"] = args.duration or 300
    elif args.sub == "multi":
        params["instances"] = args.instances
    elif args.sub == "gradient" and args.tiers:
        params["tiers"] = [int(x) for x in args.tiers.split(",")]
    elif args.sub == "cores":
        params["core_configs"] = [args.cores, None]

    eng = Engine(device_id="s5", operator="auto")
    o = eng.run_scenario(sid_map[args.sub], CacheMode.HOT, params=params)
    print(f"{o.run_id} ok={o.ok} duration_ms={o.duration_ms}")
    if not o.ok:
        print("failure:", o.failure[:300])
    rp = PROJECT_ROOT / "data" / "runs" / o.run_id / "result.json"
    if rp.exists():
        m = json.loads(rp.read_text(encoding="utf-8")).get("metrics", {})
        if args.sub == "gradient":
            for t in m.get("tiers", []):
                gr = t.get("gradient_record") or {}
                print(f"  tier {t['tier_pct']}%: 可用 {gr.get('free_after_gb')}GB | "
                      f"启动 {t.get('launch_ms')}ms | 切片 {t.get('slice_ms')}ms | "
                      f"内存峰值 {(t.get('sampling') or {}).get('ws_peak_mb')}MB")
        elif args.sub == "cores":
            for c in m.get("configs", []):
                print(f"  cores={c['cores']} affinity={c['affinity']} 切片 {c['slice_ms']}ms")
        elif args.sub == "multi":
            print("  聚合采样:", m.get("aggregate"))
            print("  单实例:", {k: v.get("single_instance", {}).get("ws_peak_mb")
                              for k, v in (m.get("per_instance") or {}).items()})
        else:
            print("  采样汇总:", m.get("sampling") or m.get("steady_state"))
    return 0 if o.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
