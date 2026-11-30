"""命令行入口。

用法：
  python -m orca_perf.cli precheck                 # 环境自检
  python -m orca_perf.cli fingerprint              # 环境指纹建档
  python -m orca_perf.cli run-s1 --cache warm -n 5 # S1 启动（冷/热/带文件）
  python -m orca_perf.cli report --runs data/runs/ # 聚合报告
  python -m orca_perf.cli sync                     # 幂等同步飞书
"""
from __future__ import annotations

import argparse
import json
import sys

from orca_perf.config import get_settings


def _validate_config_or_exit() -> None:
    from orca_perf.config import validate
    problems = validate()
    if problems:
        print("配置校验失败：", file=sys.stderr)
        for p in problems:
            print("  ×", p, file=sys.stderr)
        raise SystemExit(2)



def _coerce(v: str):
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        return v




def _effective_via(path, via: str) -> str:
    """项目类 3MF（含 Metadata/project_settings.config）自动走 open_project。

    裸 3MF（gen_samples 生成，只有 3D/3dmodel.model）走 import；
    项目类 3MF 带打印机/工艺配置，必须「打开工程」否则口径丢失。
    """
    from pathlib import Path
    import zipfile

    try:
        if via != "import" or Path(path).suffix.lower() != ".3mf":
            return via
        with zipfile.ZipFile(path) as z:
            if "Metadata/project_settings.config" in z.namelist():
                return "open_project"
    except (OSError, zipfile.BadZipFile) as e:
        print(f"  [warn] 3MF 类型探测失败，按 import 处理: {e}", file=sys.stderr)
    return via

def cmd_suite(args) -> int:
    """矩阵执行：多样本 × 多次重复（方案分层样本量入口）。

    - 样本来源：--samples（登记表 ID，如 M1,M2,M7，跑前做 sha256 校验）
      或 --models（任意文件路径列表）；
    - 每次重复使用全新实例（启动→预置→计时→优雅退出→间隔），
      repeat_index 写入 meta，数据可聚合、可复现；
    - 结束输出每组 n/中位数/P90/CV 并保存 JSON（可直接 baseline --name 固化）。
    适用 S1–S4；S5/S7 子场景内部自带多档/多轮循环，无需套用。
    """
    import json as _json
    import time as _t
    from pathlib import Path
    from orca_perf.constants import CacheMode
    from orca_perf.core.engine import Engine
    from orca_perf.core.samples import resolve_sample, _sha256
    from orca_perf.driver import app as dapp
    from orca_perf.stats.metrics import summarize

    s = get_settings()
    if getattr(args, "bridge_check", False):
        from orca_perf.driver import bridge as _bridge
        print(f"[bridge-check] orca-test-bridge 已激活，端口 {_bridge.enable()}")
    scen = args.scenario
    if scen not in ("S1", "S2", "S3", "S4"):
        print("suite 仅适用于 S1–S4；S5/S7 子场景自带循环", file=sys.stderr)
        return 2

    # 解析样本列表：[(name, path)]
    items: list[tuple[str, Path | None]] = []
    if args.case_set:
        from orca_perf.config import get_export_cases
        src, cases = get_export_cases()
        if not src.exists():
            print(f"用例集源目录不存在: {src}", file=sys.stderr)
            return 2
        if args.case_ids:
            want = {x.strip() for x in args.case_ids.split(",") if x.strip()}
            cases = [c for c in cases if c["id"] in want]
        if args.case_filter:
            kw = args.case_filter.lower()
            cases = [c for c in cases
                     if kw in (c.get("file") or "").lower()
                     or kw in (c.get("printer") or "").lower()]
        if not cases:
            print("用例集过滤后为空（检查 --case-ids / --case-filter）", file=sys.stderr)
            return 2
        for c in cases:
            p = src / c["file"]
            if not p.exists():
                print(f"用例 {c['id']} 文件缺失: {p}", file=sys.stderr)
                return 2
            actual = _sha256(p)
            if actual != c["sha256"]:
                print(f"用例 {c['id']} sha256 漂移，拒测: {c['file']}", file=sys.stderr)
                return 3
            items.append((c["id"], p))
    elif args.samples:
        for sid in [x.strip() for x in args.samples.split(",") if x.strip()]:
            e = resolve_sample(sid)
            if e.path is None:
                print(f"样本 {sid} 未入库（登记表 path 为空）", file=sys.stderr)
                return 2
            if e.sha256:
                actual = _sha256(e.path)
                if actual != e.sha256:
                    print(f"样本 {sid} sha256 校验失败，拒测", file=sys.stderr)
                    return 3
            items.append((sid, e.path))
    elif args.models:
        for p in [x.strip() for x in args.models.split(",") if x.strip()]:
            pp = Path(p).resolve()
            if not pp.exists():
                print(f"模型不存在: {pp}", file=sys.stderr)
                return 2
            items.append((pp.stem, pp))
    if scen != "S1" and not items:
        print(f"{scen} 需要 --samples 或 --models", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir).resolve() if args.out_dir else None
    if scen == "S4" and out_dir is None:
        out_dir = s.data_root / "cache" / "products" / ("suite_" + _t.strftime("%Y%m%d_%H%M%S"))
    eng = Engine(device_id=args.device, operator=args.operator)
    cache = CacheMode(args.cache)
    results: dict[str, list[float]] = {}
    run_ids: list[str] = []

    for name, path in items:
        durations: list[float] = []
        for i in range(args.repeat):
            if scen == "S1":
                o = eng.run_s1(cache, with_file=path,
                               min_free_mem_gb=args.min_free_gb)
            else:
                lr = dapp.launch(s.exe_path, s.process_names)
                try:
                    via = _effective_via(path, args.via)
                    prep = None
                    if scen in ("S3", "S4"):
                        print(f"  预置: 打开项目 {path.name}（via={via}）…", flush=True)
                        res = dapp.load_model(lr.pid, path, via=via)     # 预置（窗口外）
                        print(f"  预置: 加载完成 evidence={res['evidence']} "
                              f"dialogs={res.get('project_dialogs', [])}", flush=True)
                        prep = dapp.ensure_printer(
                            lr.pid, strict=not args.allow_project_preset)  # 统一机型
                        print(f"  预置: 打印机={prep['printer']} 工艺={prep['process']}"
                              f"{'（已切换）' if prep['changed'] else ''} "
                              f"二次弹窗={prep.get('dialogs', [])}"
                              f"{' ⚠ ' + prep['warning'] if prep.get('warning') else ''}",
                              flush=True)
                        if scen == "S4":
                            t_sl = _t.time()
                            dapp.trigger_slice(lr.pid)
                            print("  预置: 切片中（不计时）…", flush=True)
                            dapp.wait_slice_done(timeout_s=600, pid=lr.pid)  # 预置（窗口外）
                            print(f"  预置: 切片完成 {_t.time()-t_sl:.1f}s", flush=True)
                    params = {"pid": lr.pid, "model": str(path), "sample": name,
                              "via": via, "min_free_mem_gb": args.min_free_gb, "prep": prep}
                    if prep is not None:
                        params["effective_prep"] = prep
                    if scen == "S4":
                        params["out_dir"] = str(out_dir)
                    o = eng.run_scenario(scen, cache, repeat_index=i, params=params)
                finally:
                    try:
                        dapp.quit_orca(lr.pid, graceful_s=30)
                    except Exception:
                        pass
            run_ids.append(o.run_id)
            if o.ok and o.duration_ms is not None:
                durations.append(o.duration_ms)
            print(f"  {scen}/{name} rep{i+1}/{args.repeat}: ok={o.ok} "
                  f"{o.duration_ms}ms {(o.failure or '')[:60]}", flush=True)
            _t.sleep(args.gap)
        if durations:
            results[name] = durations

    report: dict = {"scenario": scen, "repeat": args.repeat,
                    "samples": [n for n, _ in items], "run_ids": run_ids, "summary": {}}
    print("=== 汇总（n / 中位数 / P90 / CV）===")
    for name, vals in results.items():
        st = summarize(vals)
        report["summary"][name] = {"n": st.n, "median_ms": round(st.median, 1),
                                   "p90_ms": round(st.p90, 1),
                                   "cv_pct": round(st.cv_pct, 2),
                                   "raw_ms": [round(x, 1) for x in st.raw]}
        print(f"  {name}: n={st.n} median={st.median:.0f}ms p90={st.p90:.0f}ms "
              f"cv={st.cv_pct:.1f}% raw={[round(x) for x in st.raw]}")
    out = s.data_root / "reports" / f"suite_{scen}_{_t.strftime('%Y%m%d_%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"汇总已保存: {out}")
    ok_all = all(len(v) >= 1 for v in results.values()) and len(results) == len(items)
    return 0 if ok_all else 1


def cmd_run(args) -> int:
    """通用场景执行：S1–S7 及子场景单跑（自动管理被测实例与前置状态）。

    S3/S4 单跑需 --model 预置状态：S3 会先预加载模型（不计入 S2 数据）；
    S4 会先预加载并预切片（不计入 S2/S3 数据）。预置动作的耗时都在计时窗口外。
    """
    import json as _json
    import time as _t
    from pathlib import Path
    from orca_perf.constants import CacheMode
    from orca_perf.core.engine import Engine
    from orca_perf.driver import app as dapp

    s = get_settings()
    if getattr(args, "bridge_check", False):
        from orca_perf.driver import bridge as _bridge
        print(f"[bridge-check] orca-test-bridge 已激活，端口 {_bridge.enable()}")
    scen = args.scenario
    params: dict = {"min_free_mem_gb": args.min_free_gb}
    for kv in args.param:
        k, v = kv.split("=", 1)
        params[k] = _coerce(v)
    model = Path(args.model).resolve() if args.model else None
    if model:
        params["model"] = str(model)
        params.setdefault("sample", model.stem)
    if args.sample:
        params["sample"] = args.sample
    if getattr(args, "perf_trace", False):
        params["perf_trace"] = True
    for fld in ("duration_s", "instances", "cycles", "seconds"):
        v = getattr(args, fld)
        if v is not None:
            params[fld] = v
    if args.tiers:
        params["tiers"] = [int(x) for x in args.tiers.split(",")]
    if args.cores:
        params["core_configs"] = [args.cores, None]
    if args.out_dir:
        params["out_dir"] = str(Path(args.out_dir).resolve())
    elif scen == "S4":
        # 单跑 S4 的产物目录默认值（与 suite 一致，按次建目录避免串产物）
        params["out_dir"] = str((s.data_root / "cache" / "products" /
                                 ("run_" + _t.strftime("%Y%m%d_%H%M%S"))).resolve())

    eng = Engine(device_id=args.device, operator=args.operator)
    cache = CacheMode(args.cache)

    if scen == "S1":
        o = eng.run_s1(cache, with_file=model)
    elif scen in ("S2", "S3", "S4"):
        if scen == "S2" and model is None:
            print("S2 需要 --model 指定模型文件", file=sys.stderr)
            return 2
        if scen in ("S3", "S4") and model is None:
            print(f"{scen} 单跑需要 --model 预置状态"
                  f"（S3 预加载；S4 预加载+预切片）", file=sys.stderr)
            return 2
        lr = dapp.launch(s.exe_path, s.process_names)
        try:
            via = _effective_via(model, args.via)
            if scen in ("S3", "S4"):
                print(f"预置: 打开项目 {model.name}（via={via}）…", flush=True)
                res = dapp.load_model(lr.pid, model, via=via)     # 预置（计时窗口外）
                print(f"预置: 加载完成 evidence={res['evidence']} "
                      f"dialogs={res.get('project_dialogs', [])}", flush=True)
                prep = dapp.ensure_printer(
                    lr.pid, strict=not args.allow_project_preset)     # 统一机型（项目类 3MF）
                params["effective_prep"] = prep
                print(f"预置: 打印机={prep['printer']} 工艺={prep['process']}"
                      f"{'（已切换）' if prep['changed'] else ''} "
                      f"二次弹窗={prep.get('dialogs', [])}", flush=True)
                if scen == "S4":
                    t_sl = _t.time()
                    dapp.trigger_slice(lr.pid)
                    print("预置: 切片中（不计时）…", flush=True)
                    dapp.wait_slice_done(timeout_s=600, pid=lr.pid)  # 预置（计时窗口外）
                    print(f"预置: 切片完成 {_t.time()-t_sl:.1f}s", flush=True)
            else:
                params["via"] = via
            params["pid"] = lr.pid
            if scen in ("S3", "S4"):
                params["prep"] = prep
            o = eng.run_scenario(scen, cache, params=params)
        finally:
            try:
                dapp.quit_orca(lr.pid, graceful_s=30)
            except Exception:
                pass
    else:
        o = eng.run_scenario(scen, cache, params=params)

    print(f"{o.run_id} ok={o.ok} duration_ms={o.duration_ms}")
    if not o.ok:
        print("failure:", o.failure[:300])
    rp = s.data_root / "runs" / o.run_id / "result.json"
    if rp.exists():
        m = _json.loads(rp.read_text(encoding="utf-8")).get("metrics", {})
        keep = {k: m[k] for k in ("end_evidence", "size_mb", "motion_segments",
                                  "sampling", "steady_state", "tiers", "configs",
                                  "durations_ms", "ws_mb", "median_fps", "fps_1pct_low")
                if k in m}
        if keep:
            print("metrics:", _json.dumps(keep, ensure_ascii=False)[:800])
    return 0 if o.ok else 1

def cmd_fps_suite(args) -> int:
    """S7_FPS 多轮：每个操作热身 W 轮 + 正式 N 轮，每轮各算 p95，再取各轮 p95 的中位数 / CV。

    规范口径：丢弃热身；任一正式轮失败则该组不可作基线。--ab-trace 时 trace 关/开交替执行
    （每轮交换先后，抵消热漂移/后台漂移），输出打点开销是否在噪声内。
    """
    import json as _json
    import time as _t
    from pathlib import Path
    from orca_perf.constants import CacheMode
    from orca_perf.core.engine import Engine
    from orca_perf.stats import frames as fstats

    s = get_settings()
    eng = Engine(device_id=args.device, operator=args.operator)
    ops = [o.strip() for o in args.op.split(",") if o.strip()]
    variants = [False, True] if args.ab_trace else [bool(args.perf_trace)]
    model = Path(args.model).resolve() if args.model else None
    runs: list[dict] = []
    total = len(ops) * (args.warmup + args.repeat) * len(variants)
    k = 0
    for op in ops:
        for i in range(args.warmup + args.repeat):
            order = variants if i % 2 == 0 else list(reversed(variants))
            for trace_on in order:
                k += 1
                params = {"op": op, "seconds": args.seconds, "hz": args.hz, "perf_trace": trace_on,
                          "min_free_mem_gb": args.min_free_gb}
                if model:
                    params["model"] = str(model)
                    params["sample"] = model.stem
                o = eng.run_scenario("S7_FPS", CacheMode.HOT, repeat_index=i, params=params)
                rp = s.data_root / "runs" / o.run_id / "result.json"
                m = _json.loads(rp.read_text(encoding="utf-8")).get("metrics", {}) if rp.exists() else {}
                pm = m.get("presentmon") or {}
                ct = m.get("canvas_trace") or {}
                rec = {
                    "op": op, "trace": trace_on, "index": i, "warmup": i < args.warmup,
                    "run_id": o.run_id, "ok": o.ok, "failure": (o.failure or "")[:200],
                    "p95_ms": pm.get("p95_ms"), "p99_ms": pm.get("p99_ms"), "p50_ms": pm.get("p50_ms"),
                    "over_budget_pct": pm.get("over_budget_pct"), "frames": pm.get("frames"),
                    "achieved_hz": (m.get("input") or {}).get("achieved_hz"),
                    "refresh_hz": m.get("refresh_hz"),
                    "trace_render_cpu_p95": (ct.get("render_cpu") or {}).get("p95_ms"),
                    "trace_interval_p95": (ct.get("interval") or {}).get("p95_ms"),
                }
                runs.append(rec)
                tag = "热身" if rec["warmup"] else "正式"
                print(f"[{k}/{total}] {op} trace={'on' if trace_on else 'off'} {tag}#{i} "
                      f"ok={o.ok} p95={rec['p95_ms']} over={rec['over_budget_pct']}% "
                      f"{('FAIL ' + rec['failure'][:80]) if not o.ok else ''}", flush=True)
                _t.sleep(args.gap)

    groups: dict = {}
    for op in ops:
        for trace_on in variants:
            rs = [r for r in runs if r["op"] == op and r["trace"] == trace_on and not r["warmup"]]
            ok = [r for r in rs if r["ok"] and r["p95_ms"] is not None]
            g = {"runs": len(rs), "ok_runs": len(ok), "valid_for_baseline": len(ok) == args.repeat == len(rs)}
            if ok:
                g["p95_ms"] = fstats.aggregate_runs([r["p95_ms"] for r in ok])
                g["over_budget_pct"] = fstats.aggregate_runs([r["over_budget_pct"] for r in ok])
                g["p99_ms"] = fstats.aggregate_runs([r["p99_ms"] for r in ok])
                if trace_on and all(r["trace_render_cpu_p95"] is not None for r in ok):
                    g["trace_render_cpu_p95_ms"] = fstats.aggregate_runs([r["trace_render_cpu_p95"] for r in ok])
            groups[f"{op}|trace={'on' if trace_on else 'off'}"] = g
    ab = {}
    if args.ab_trace:
        for op in ops:
            off = [r["p95_ms"] for r in runs if r["op"] == op and not r["trace"] and not r["warmup"] and r["ok"]]
            on = [r["p95_ms"] for r in runs if r["op"] == op and r["trace"] and not r["warmup"] and r["ok"]]
            if len(off) >= 2 and len(on) >= 2:
                ab[op] = fstats.ab_compare(off, on)

    out = Path(args.out) if args.out else s.data_root / "reports" / f"fps_suite_{_t.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    report = {"params": {"ops": ops, "repeat": args.repeat, "warmup": args.warmup, "seconds": args.seconds,
                         "hz": args.hz, "ab_trace": bool(args.ab_trace), "model": str(model) if model else None},
              "groups": groups, "ab_trace": ab, "runs": runs}
    out.write_text(_json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n== 汇总（每轮 p95 的中位数 / 范围 / CV；热身已丢弃）==")
    for key, g in groups.items():
        p = g.get("p95_ms") or {}
        ob = g.get("over_budget_pct") or {}
        print(f"  {key:22s} n={g['ok_runs']}/{g['runs']} 基线可用={g['valid_for_baseline']}  "
              f"p95 中位 {p.get('median')}ms [{p.get('min')}–{p.get('max')}] CV {p.get('cv_pct')}%  "
              f"超预算中位 {ob.get('median')}%")
    for op, c in ab.items():
        print(f"  A/B {op}: trace 开/关 p95 中位差 {c['delta_median_pct']}%（噪声 {c['noise_pct']}%）→ {c['verdict']}")
    print(f"报告：{out}")
    return 0 if all(g["valid_for_baseline"] for g in groups.values()) else 1


def cmd_setup_tools(args) -> int:
    """外部工具自动就绪：PresentMon 缺失则 winget 安装（portable，无需管理员），再真实试采验证。"""
    from orca_perf.env import tools

    s = get_settings()
    exe = tools.find_presentmon(s.ui.get("selectors", {}))
    if exe:
        print(f"PresentMon 已安装：{exe}", flush=True)
    else:
        print("PresentMon 未安装，winget 安装中（Intel.PresentMon.Console，portable）…", flush=True)
        ok, info = tools.install_presentmon()
        if not ok:
            print(f"[FAIL] 安装失败：{info}", file=sys.stderr)
            return 1
        exe = info
        print(f"已安装：{exe}", flush=True)
    ok, detail = tools.probe_presentmon(exe, seconds=args.probe_seconds)
    if ok:
        print(f"[OK] PresentMon 可采样：{detail}")
        return 0
    hint = tools.rights_hint(tools.token_capture_rights())
    print(f"[FAIL] PresentMon 试采失败：{detail}" + (f"\n=> {hint}" if hint else ""), file=sys.stderr)
    return 1


def cmd_golden(args) -> int:
    """生成/重建黄金 datadir（每次启动复制它作 --datadir，见 core/datadir.py）。"""
    import json as _json
    from orca_perf.core import datadir as _dd

    s = get_settings()
    print(f"黄金 datadir：{s.golden_datadir}（被测包 {s.exe_path}）", flush=True)
    try:
        m = _dd.build_golden(s.golden_datadir, s.exe_path, s.process_names, warm=not args.no_warm)
    except Exception as e:
        print(f"[FAIL] {e}", file=sys.stderr)
        return 1
    print("[OK] 必需键:", ", ".join(m["required_keys"]))
    print("     去噪键:", _json.dumps(m["noise_app_keys"], ensure_ascii=False))
    print("     保持 Orca 默认（会改变被测路径，故意不写）:", ", ".join(m["path_keys_left_default"]))
    if m.get("warm"):
        print(f"     预热启动 {m['warm']['seconds']}s，启动弹窗处理: {m['warm']['startup_dialogs'] or '无'}")
    return 0


def cmd_precheck(_args) -> int:
    from orca_perf.env import precheck
    s = get_settings()
    rep = precheck.run(s.process_names)
    print(rep.summary())
    return 0 if rep.passed else 1


def cmd_fingerprint(args) -> int:
    from orca_perf.config import get_devices
    from orca_perf.env import fingerprint
    fp = fingerprint.collect()
    print(json.dumps(fp.__dict__, ensure_ascii=False, indent=2))
    print("fingerprint_id:", fp.fingerprint_id())
    if args.check:
        drift = fingerprint.check_drift(fp, get_devices())
        print("漂移检测:", "一致" if not drift else f"{len(drift)} 项漂移")
        for d in drift:
            print("  ×", d)
        return 1 if any("不符" in d or "实测" in d for d in drift) else 0
    return 0


def cmd_run_s1(args) -> int:
    from pathlib import Path
    from orca_perf.constants import CacheMode
    from orca_perf.core.runner import ScenarioRunner
    runner = ScenarioRunner(device_id=args.device, operator=args.operator)
    with_file = Path(args.with_file) if args.with_file else None
    outcomes = [
        runner.run_s1(CacheMode(args.cache), with_file=with_file, repeat_index=i,
                      min_free_mem_gb=args.min_free_gb)
        for i in range(args.repeat)
    ]
    ok = all(o.ok for o in outcomes)
    for o in outcomes:
        print(f"run_id={o.run_id} ok={o.ok} duration_ms={o.duration_ms} {o.failure}")
    return 0 if ok else 1


def cmd_report(args) -> int:
    from pathlib import Path
    from orca_perf.report import render
    from orca_perf.report.aggregate import aggregate

    s = get_settings()
    runs_root = Path(args.runs) if args.runs else s.data_root / "runs"
    ids = ([x.strip() for x in args.run_ids.split(",") if x.strip()]
           if args.run_ids else None)
    if args.out or args.format in ("md", "html"):
        try:
            p = render.write_report(runs_root, ids,
                                    Path(args.out) if args.out else None,
                                    args.format)
        except FileNotFoundError as e:
            print(str(e), file=sys.stderr)
            return 2
        print(f"报告已生成: {p}")
        return 0
    rows = aggregate(runs_root, ids)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


def cmd_baseline(args) -> int:
    from pathlib import Path
    from orca_perf.report.aggregate import aggregate
    from orca_perf.report.compare import save_baseline
    s = get_settings()
    run_ids = [x.strip() for x in args.run_ids.split(",")] if args.run_ids else None
    rows = aggregate(Path(args.runs) if args.runs else s.data_root / "runs",
                     run_ids=run_ids)
    out = Path(args.out) if args.out else s.data_root / "baselines" / f"{args.name}.json"
    save_baseline(rows, out, tier=args.name, note=args.note or "")
    print(f"基线已保存: {out}（{len(rows)} 组）")
    return 0


def cmd_compare(args) -> int:
    import json as _json
    from pathlib import Path
    from orca_perf.report.aggregate import aggregate
    from orca_perf.report.compare import compare, format_report
    s = get_settings()
    baseline = _json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    rows = aggregate(Path(args.runs) if args.runs else s.data_root / "runs")
    verdicts = compare(rows, baseline, s.thresholds)
    print(format_report(verdicts, baseline.get("tier", "baseline")))
    red = [v for v in verdicts if v["level"] == "REGRESSION"]
    return 1 if red else 0


def cmd_sync(args) -> int:
    from pathlib import Path
    from orca_perf.report import feishu_sync
    s = get_settings()
    bad = 0
    ids = [x.strip() for x in args.run_ids.split(",") if x.strip()] if args.run_ids else None
    for name, ok, msg in feishu_sync.sync_all(
            Path(args.runs) if args.runs else s.data_root / "runs", ids):
        print(f"{'OK ' if ok else '...'} {name}: {msg}")
        bad += 0 if ok else 1
    if args.baseline:
        for name, ok, msg in feishu_sync.sync_baseline(Path(args.baseline)):
            print(f"{'OK ' if ok else '...'} baseline {name}: {msg}")
            bad += 0 if ok else 1
    return 0 if bad == 0 else 1


def cmd_samples(args) -> int:
    from orca_perf.core.samples import verify_library
    rows = verify_library()
    bad = 0
    for r in rows:
        flag = "OK " if (r["exists"] and r["sha256_ok"] is not False) else "..."
        print(f"{flag} {r['sample']}: exists={r['exists']} "
              f"sha256={r['sha256_ok']} {r['detail']}")
        if not r["exists"] or r["sha256_ok"] is False:
            bad += 1
    return 1 if (bad and args.verify) else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="orca-perf")
    sub = p.add_subparsers(dest="cmd", required=True)

    suite = sub.add_parser("suite", help="矩阵执行：多样本 × 多次重复（S1–S4）")
    suite.add_argument("--scenario", required=True, choices=["S1", "S2", "S3", "S4"])
    suite.add_argument("--samples", default=None, help="登记表样本 ID，如 M1,M2,M7（跑前 sha256 校验）")
    suite.add_argument("--models", default=None, help="任意模型文件路径，逗号分隔")
    suite.add_argument("--repeat", type=int, default=5, help="每样本重复次数（基线 v1 建议 10）")
    suite.add_argument("--gap", type=float, default=2.0, help="重复间间隔秒数")
    suite.add_argument("--cache", choices=["hot", "cold"], default="hot")
    suite.add_argument("--via", choices=["import", "open_project"], default="import")
    suite.add_argument("--allow-project-preset", action="store_true",
                       help="工艺切换失败时保留项目自带工艺继续（记录实际值；默认严格中止）")
    suite.add_argument("--case-set", choices=["export"], default=None,
                       help="按用例清单跑（export=config/export_cases.yaml，G-code 导出用例集）")
    suite.add_argument("--case-ids", default=None,
                       help="case-set 内只跑这些 ID（逗号分隔，如 GC001,GC002）")
    suite.add_argument("--case-filter", default=None,
                       help="case-set 内按来源机型/文件名子串过滤（如 Bambu 或 卡皮巴拉）")
    suite.add_argument("--out-dir", default=None, help="S4 产物目录（默认 data/cache/products/suite_<ts>）")
    suite.add_argument("--min-free-gb", type=float, default=8.0)
    suite.add_argument("--device", default="")
    suite.add_argument("--operator", default="")
    suite.add_argument("--bridge-check", action="store_true", help="激活 orca-test-bridge，在计时窗口外用桥内部状态复核 S2/S3 终点（需插桩包；正式基线勿开）")
    suite.set_defaults(func=cmd_suite)

    run = sub.add_parser("run", help="通用场景执行（S1–S7 及子场景）")
    run.add_argument("--scenario", required=True,
                     help="S1..S7 / S5_IDLE..S5_CORES / S7_LS / S7_FPS")
    run.add_argument("--cache", choices=["hot", "cold"], default="hot")
    run.add_argument("--model", default=None)
    run.add_argument("--sample", default=None)
    run.add_argument("--via", choices=["import", "open_project"], default="import")
    run.add_argument("--allow-project-preset", action="store_true",
                     help="工艺切换失败时保留项目自带工艺继续（记录实际值；默认严格中止）")
    run.add_argument("--duration", type=float, default=None, dest="duration_s")
    run.add_argument("--instances", type=int, default=None)
    run.add_argument("--tiers", default=None, help="如 0,25,50,75")
    run.add_argument("--cores", type=int, default=None)
    run.add_argument("--cycles", type=int, default=None)
    run.add_argument("--seconds", type=float, default=None)
    run.add_argument("--perf-trace", action="store_true", dest="perf_trace",
                     help="S7_FPS：开启 ORCA_PERF_TRACE 画布帧/提交打点（需 orca-test-bridge 插装包，诊断用）")
    run.add_argument("--out-dir", default=None)
    run.add_argument("--min-free-gb", type=float, default=8.0)
    run.add_argument("--param", action="append", default=[], help="key=value，可重复")
    run.add_argument("--device", default="")
    run.add_argument("--operator", default="")
    run.add_argument("--bridge-check", action="store_true", help="激活 orca-test-bridge，在计时窗口外用桥内部状态复核 S2/S3 终点（需插桩包；正式基线勿开）")
    run.set_defaults(func=cmd_run)

    sub.add_parser("precheck").set_defaults(func=cmd_precheck)

    fs = sub.add_parser("fps-suite", help="S7_FPS 多轮（热身+N 轮，每轮 p95 → 中位数/CV），可 --ab-trace 对照打点开销")
    fs.add_argument("--op", default="rotate", help="rotate,pan,zoom（逗号分隔）")
    fs.add_argument("--repeat", type=int, default=10)
    fs.add_argument("--warmup", type=int, default=1)
    fs.add_argument("--seconds", type=float, default=10.0)
    fs.add_argument("--hz", type=float, default=240.0)
    fs.add_argument("--model", default=None)
    fs.add_argument("--perf-trace", action="store_true")
    fs.add_argument("--ab-trace", action="store_true", help="trace 关/开交替执行并对比 p95（打点开销）")
    fs.add_argument("--gap", type=float, default=2.0)
    fs.add_argument("--min-free-gb", type=float, default=8.0)
    fs.add_argument("--out", default=None)
    fs.add_argument("--device", default="")
    fs.add_argument("--operator", default="")
    fs.set_defaults(func=cmd_fps_suite)

    st = sub.add_parser("setup-tools", help="外部工具自动就绪：PresentMon 缺失则 winget 安装并试采验证")
    st.add_argument("--probe-seconds", type=float, default=2.0)
    st.set_defaults(func=cmd_setup_tools)

    gd = sub.add_parser("golden", help="生成/重建黄金 datadir（每次启动复制其副本作 --datadir）")
    gd.add_argument("--no-warm", action="store_true", help="只写配置，不预热启动一次")
    gd.set_defaults(func=cmd_golden)

    fp = sub.add_parser("fingerprint")
    fp.add_argument("--check", action="store_true",
                    help="与 devices.yaml 比对漂移（任一项不符退出码 1）")
    fp.set_defaults(func=cmd_fingerprint)

    spl = sub.add_parser("samples")
    spl.add_argument("--verify", action="store_true", help="sha256 校验不过时退出码 1")
    spl.set_defaults(func=cmd_samples)

    s1 = sub.add_parser("run-s1")
    s1.add_argument("--cache", choices=["cold", "hot"], default="hot")
    s1.add_argument("--with-file", default=None, help="带文件启动的 3MF 路径")
    s1.add_argument("-n", "--repeat", type=int, default=5)
    s1.add_argument("--min-free-gb", type=float, default=8.0,
                    help="可用内存门槛（冒烟调试可放宽到 3.0；正式基线保持默认）")
    s1.add_argument("--device", default="")
    s1.add_argument("--operator", default="")
    s1.set_defaults(func=cmd_run_s1)

    rep = sub.add_parser("report")
    rep.add_argument("--runs", default=None, help="runs 根目录（默认 data/runs）")
    rep.add_argument("--run-ids", default=None,
                     help="只报告这些 run_id（逗号分隔；单跑/本批数据出报告用）")
    rep.add_argument("--out", default=None,
                     help="输出文件（.md/.html；缺省 data/reports/report_<ts>.*）")
    rep.add_argument("--format", choices=["json", "md", "html"], default=None,
                     help="输出格式；缺省有 --out 按后缀，否则打印 JSON 聚合")
    rep.set_defaults(func=cmd_report)

    bl = sub.add_parser("baseline")
    bl.add_argument("--name", required=True, help="基线名（v1 / approved / candidate 语义自定）")
    bl.add_argument("--runs", default=None)
    bl.add_argument("--out", default=None)
    bl.add_argument("--note", default="")
    bl.add_argument("--run-ids", default=None,
                    help="只取这些 run_id（逗号分隔；suite 输出的 JSON 里可直接复制）")
    bl.set_defaults(func=cmd_baseline)

    cmp_ = sub.add_parser("compare")
    cmp_.add_argument("--baseline", required=True)
    cmp_.add_argument("--runs", default=None)
    cmp_.set_defaults(func=cmd_compare)

    sync = sub.add_parser("sync")
    sync.add_argument("--runs", default=None)
    sync.add_argument("--run-ids", default=None,
                      help="只同步这些 run_id（逗号分隔；正式批次按批推送用）")
    sync.add_argument("--baseline", default=None,
                      help="同时把基线 JSON 写入「基线汇总」表（如 data/baselines/v1.json）")
    sync.set_defaults(func=cmd_sync)

    args = p.parse_args(argv)
    _validate_config_or_exit()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
