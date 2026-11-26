# -*- coding: utf-8 -*-
"""S7 场景执行入口。

用法：
  python scripts/run_s7.py --sub ls --cycles 3          # 长稳快验（全量跑 30 轮约 2–3h）
  python scripts/run_s7.py --sub ls                     # 默认 30 轮
  python scripts/run_s7.py --sub fps --seconds 15       # 帧率（需 PresentMon）
  python scripts/run_s7.py --sub fps --sample cases/models/M3/M3_big.3mf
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
    ap.add_argument("--sub", choices=["ls", "fps"], required=True)
    ap.add_argument("--cycles", type=int, default=30)
    ap.add_argument("--seconds", type=float, default=15)
    ap.add_argument("--sample", default=None)
    ap.add_argument("--settle", type=float, default=3.0)
    ap.add_argument("--min-free-gb", type=float, default=3.0)
    args = ap.parse_args(argv)

    eng = Engine(device_id="s7", operator="auto")
    if args.sub == "ls":
        params = {"cycles": args.cycles, "settle_s": args.settle,
                  "min_free_mem_gb": args.min_free_gb}
        if args.sample:
            params["sample"] = args.sample
        o = eng.run_scenario("S7_LS", CacheMode.HOT, params=params)
    else:
        params = {"seconds": args.seconds, "min_free_mem_gb": args.min_free_gb}
        if args.sample:
            params["sample"] = args.sample
        o = eng.run_scenario("S7_FPS", CacheMode.HOT, params=params)

    print(f"{o.run_id} ok={o.ok} duration_ms={o.duration_ms}")
    if not o.ok:
        print("failure:", o.failure[:300])
    # 结果摘要
    rp = PROJECT_ROOT / "data" / "runs" / o.run_id / "result.json"
    if rp.exists():
        res = json.loads(rp.read_text(encoding="utf-8"))
        m = res.get("metrics", {})
        if args.sub == "ls" and "durations_ms" in m:
            print("逐轮切片耗时(ms):", m["durations_ms"])
            print("逐轮工作集(MB):", m["ws_mb"])
            print(f"内存首3→末3均值差: {m.get('mem_delta_mb(first3→last3)')}MB | "
                  f"斜率: {m.get('mem_slope_mb_per_cycle')}MB/cycle | "
                  f"泄漏疑似: {m.get('leak_suspect')} | 重算验证: {m.get('recompute_verified')}")
        if args.sub == "fps":
            print("帧率:", {k: m.get(k) for k in
                           ("frames", "median_fps", "fps_1pct_low", "median_ms")})
    return 0 if o.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
