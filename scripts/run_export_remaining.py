# -*- coding: utf-8 -*-
"""G-code 导出用例总控 —— 顺序跑完 config/export_cases.yaml 中尚未成功的用例。

设计：
- 每个用例独立起一个 suite 进程（崩溃/失败不影响后续），跳过已有成功 run 的用例；
- 日志追加到 data/cache/export_remaining.log（含开始/结束/耗时/失败摘要）；
- 用 --allow-project-preset：多盘项目工艺面板无法自动切换时保留项目工艺并记录；
- 本脚本以独立进程运行（PowerShell Start-Process），不受单次命令时长限制。

用法：
  python scripts/run_export_remaining.py            # 跑所有未成功用例
  python scripts/run_export_remaining.py --limit 6  # 只跑前 N 个（分批）
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = ROOT / "config" / "export_cases.yaml"
LOG = ROOT / "data" / "cache" / "export_remaining.log"


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def done_ids() -> set[str]:
    done: set[str] = set()
    for p in glob.glob(str(ROOT / "data" / "runs" / "*" / "meta.json")):
        try:
            m = json.loads(Path(p).read_text(encoding="utf-8"))
        except Exception:
            continue
        s = m.get("sample") or ""
        if m.get("scenario") == "S4" and s.startswith("GC"):
            rp = Path(p).with_name("result.json")
            if rp.exists():
                try:
                    r = json.loads(rp.read_text(encoding="utf-8"))
                    if r.get("duration_ms") is not None:
                        done.add(s)
                except Exception:
                    pass
    return done


def run_case(case: dict) -> tuple[bool, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    cmd = [sys.executable, "-m", "orca_perf.cli", "suite",
           "--scenario", "S4", "--case-set", "export",
           "--case-ids", case["id"], "--repeat", "1",
           "--min-free-gb", "3.0", "--allow-project-preset"]
    try:
        r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900, env=env)
    except subprocess.TimeoutExpired:
        return False, "suite 进程超时 900s"
    out = (r.stdout or "").strip()
    if "ok=True" in out:
        return True, ""
    tail = " | ".join(out.splitlines()[-4:])[:300]
    return False, tail or (r.stderr or "")[:300]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 个（0=全部）")
    args = ap.parse_args()

    cases = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]
    done = done_ids()
    todo = [c for c in cases if c["id"] not in done]
    if args.limit:
        todo = todo[: args.limit]
    log(f"==== 开始：total={len(cases)} done={len(done)} todo={len(todo)} ====")
    ok = fail = 0
    for i, case in enumerate(todo, 1):
        t0 = time.time()
        log(f"[{i}/{len(todo)}] {case['id']} {case['file'][:60]} ({case['size_mb']}MB)")
        passed, why = run_case(case)
        dur = time.time() - t0
        if passed:
            ok += 1
            log(f"    PASS {dur:.0f}s")
        else:
            fail += 1
            log(f"    FAIL {dur:.0f}s {why}")
    log(f"==== 结束：ok={ok} fail={fail} ====")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
