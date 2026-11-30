# -*- coding: utf-8 -*-
"""无头 CLI 批量性能测试（基于 export_cases.yaml）→ 生成 HTML + CSV + Markdown 报告。

在隔离桌面（无 GUI 交互会话）下使用 Snapmaker Orca CLI（--allow-newer-file --slice 1）
实测每条 3MF 用例的「加载 + 第 1 盘切片 + G-code 导出」全流程耗时、CPU/内存峰值
以及 G-code 产物刀路校验，并输出自包含 HTML 报告与 CSV/MD 表格。
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from orca_perf.config import get_export_cases
from orca_perf.env import fingerprint as envfp
from orca_perf.monitor.sampler import ProcessSampler, summarize_samples
from orca_perf.parser import gcode_check

DEFAULT_EXE = r"E:\snaporca\1119portable-250\Snapmaker_Orca\snapmaker-orca.exe"


def run_one(exe: str, case: dict, model_path: Path, work_dir: Path,
            timeout_s: int, keep_gcode: bool) -> dict:
    case_out = work_dir / case["id"]
    if case_out.exists():
        shutil.rmtree(case_out, ignore_errors=True)
    case_out.mkdir(parents=True, exist_ok=True)

    cmd = [exe, "--allow-newer-file", "--slice", "1",
           "--outputdir", str(case_out), str(model_path)]
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
    )
    sampler = ProcessSampler([proc.pid], interval_s=0.5)
    sampler.start()
    timed_out = False
    stdout_tail = stderr_tail = ""
    try:
        out, err = proc.communicate(timeout=timeout_s)
        stdout_tail = (out or "").strip()[-400:]
        stderr_tail = (err or "").strip()[-400:]
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        out, err = proc.communicate()
        stdout_tail = (out or "").strip()[-400:]
        stderr_tail = (err or "").strip()[-400:]
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    samples = sampler.stop()
    sm = summarize_samples(samples)

    gcodes = sorted(case_out.glob("*.gcode"))
    chk = None
    if gcodes:
        chk = gcode_check.check(gcodes[0])

    ok = (not timed_out) and (proc.returncode == 0) and (chk is not None and chk.ok)
    reason = ""
    if timed_out:
        reason = f"超时 >{timeout_s}s"
    elif proc.returncode != 0:
        lines_all = [ln.strip() for ln in (stderr_tail + "\n" + stdout_tail).splitlines() if ln.strip()]
        err_line = next(
            (ln for ln in reversed(lines_all)
             if ("error" in ln.lower() or "fail" in ln.lower())
             and "Slic3r::CLI::run found error" not in ln),
            lines_all[-1] if lines_all else f"exit={proc.returncode}",
        )
        signed_rc = proc.returncode - 2**32 if proc.returncode > 2**31 else proc.returncode
        reason = f"exit={signed_rc}: {err_line[:160]}"
    elif chk is None:
        reason = "未生成 .gcode 文件"
    elif not chk.ok:
        reason = f"G-code校验失败: {chk.reason}"

    if not keep_gcode:
        shutil.rmtree(case_out, ignore_errors=True)

    return {
        "id": case["id"],
        "file": case["file"],
        "printer": case.get("printer", "?"),
        "plates": case.get("plates", 0),
        "model_mb": case.get("size_mb", 0.0),
        "ok": ok,
        "exit_code": -999 if timed_out else proc.returncode,
        "duration_ms": elapsed_ms,
        "duration_s": round(elapsed_ms / 1000, 2),
        "cpu_peak_pct": sm.get("cpu_peak_pct", 0.0),
        "ws_peak_mb": sm.get("ws_peak_mb", 0.0),
        "commit_peak_mb": sm.get("commit_peak_mb", 0.0),
        "gcode_mb": chk.size_mb if chk else 0.0,
        "motion_segments": chk.motion_segments if chk else 0,
        "has_end_mark": chk.has_end_mark if chk else False,
        "reason": reason,
    }


def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "id", "file", "printer", "plates", "model_mb", "ok", "exit_code",
        "duration_s", "cpu_peak_pct", "ws_peak_mb", "commit_peak_mb",
        "gcode_mb", "motion_segments", "has_end_mark", "reason",
    ]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def write_markdown(rows: list[dict], meta: dict, path: Path) -> None:
    passed = [r for r in rows if r["ok"]]
    failed = [r for r in rows if not r["ok"]]
    durs = [r["duration_s"] for r in passed]
    med = round(statistics.median(durs), 2) if durs else 0
    p90 = round(sorted(durs)[min(len(durs) - 1, int(len(durs) * 0.9))], 2) if durs else 0
    lines = [
        f"# Models.zip 性能测试报告（{meta['generated']}）",
        "",
        f"- **设备**：`{meta['hostname']}`（{meta['cpu']} / {meta['ram_gb']}GB）",
        f"- **被测程序**：`{meta['exe']}`（CLI 无头模式 `--allow-newer-file --slice 1`）",
        f"- **样本目录**：`{meta['source_dir']}`",
        f"- **汇总**：共执行 **{len(rows)}** 项 ｜ 通过 **{len(passed)}** ｜ 失败 **{len(failed)}** ｜ "
        f"耗时中位数 **{med}s** ｜ P90 **{p90}s**",
        "",
        "| ID | 文件名 | 来源机型 | 盘数 | 模型(MB) | 状态 | 耗时(s) | 峰值CPU(%) | 峰值内存(MB) | G-code(MB) | 运动段 | 备注 |",
        "|---|---|---|---:|---:|---|---:|---:|---:|---:|---:|---|",
    ]
    for r in rows:
        st = "PASS" if r["ok"] else "FAIL"
        lines.append(
            f"| {r['id']} | {r['file']} | {r['printer']} | {r['plates']} | {r['model_mb']} | "
            f"**{st}** | {r['duration_s']} | {r['cpu_peak_pct']} | {r['ws_peak_mb']} | "
            f"{r['gcode_mb']} | {r['motion_segments']} | {r['reason']} |"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def write_html(rows: list[dict], meta: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    passed = [r for r in rows if r["ok"]]
    failed = [r for r in rows if not r["ok"]]
    durs = [r["duration_s"] for r in passed]
    med = round(statistics.median(durs), 2) if durs else 0
    p90 = round(sorted(durs)[min(len(durs) - 1, int(len(durs) * 0.9))], 2) if durs else 0
    max_ws = max((r["ws_peak_mb"] for r in rows), default=0)
    total_s = round(sum(r["duration_s"] for r in rows), 1)
    max_dur = max(durs, default=1.0) or 1.0

    trs = []
    for r in rows:
        badge = '<span class="badge pass">PASS</span>' if r["ok"] else '<span class="badge fail">FAIL</span>'
        pct = min(100, int(r["duration_s"] / max_dur * 100)) if r["ok"] else 0
        bar = f'<div class="bar-wrap"><div class="bar" style="width:{pct}%"></div><span>{r["duration_s"]:.2f}s</span></div>'
        trs.append(
            f"<tr data-status=\"{'pass' if r['ok'] else 'fail'}\">"
            f"<td><code>{html.escape(r['id'])}</code></td>"
            f"<td class='fname' title='{html.escape(r['file'])}'>{html.escape(r['file'])}</td>"
            f"<td>{html.escape(str(r['printer']))}</td>"
            f"<td class='num'>{r['plates']}</td>"
            f"<td class='num'>{r['model_mb']:.1f}</td>"
            f"<td>{badge}</td>"
            f"<td class='num'>{bar}</td>"
            f"<td class='num'>{r['cpu_peak_pct']:.1f}%</td>"
            f"<td class='num'>{r['ws_peak_mb']:.1f}</td>"
            f"<td class='num'>{r['gcode_mb']:.2f}</td>"
            f"<td class='num'>{r['motion_segments']:,}</td>"
            f"<td class='err'>{html.escape(r['reason'])}</td>"
            f"</tr>"
        )

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>Snapmaker Orca Models.zip 性能测试报告</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --text:#e2e8f0; --muted:#94a3b8; --border:#334155; --accent:#38bdf8; --pass:#22c55e; --fail:#ef4444; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:24px; background:var(--bg); color:var(--text); font-family:"Segoe UI","Microsoft YaHei",sans-serif; font-size:14px; }}
  h1 {{ margin:0 0 8px; font-size:22px; }}
  .meta {{ color:var(--muted); margin-bottom:20px; line-height:1.7; }}
  .meta code {{ background:#0b1220; padding:2px 6px; border-radius:4px; color:#cbd5e1; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-bottom:20px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px 16px; }}
  .card .k {{ color:var(--muted); font-size:12px; }}
  .card .v {{ font-size:24px; font-weight:700; margin-top:4px; }}
  .card .v.pass {{ color:var(--pass); }}
  .card .v.fail {{ color:var(--fail); }}
  .toolbar {{ display:flex; gap:10px; margin-bottom:12px; align-items:center; flex-wrap:wrap; }}
  .toolbar input {{ background:var(--card); border:1px solid var(--border); color:var(--text); padding:6px 10px; border-radius:6px; min-width:240px; }}
  .toolbar button {{ background:var(--card); border:1px solid var(--border); color:var(--text); padding:6px 12px; border-radius:6px; cursor:pointer; }}
  .toolbar button.active {{ border-color:var(--accent); color:var(--accent); }}
  .table-wrap {{ overflow-x:auto; background:var(--card); border:1px solid var(--border); border-radius:10px; }}
  table {{ width:100%; border-collapse:collapse; }}
  th, td {{ padding:9px 10px; border-bottom:1px solid var(--border); text-align:left; white-space:nowrap; }}
  th {{ background:#162032; color:var(--muted); font-weight:600; position:sticky; top:0; cursor:pointer; }}
  tr:hover td {{ background:rgba(56,189,248,.06); }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  td.fname {{ max-width:280px; overflow:hidden; text-overflow:ellipsis; }}
  td.err {{ max-width:260px; overflow:hidden; text-overflow:ellipsis; color:#fca5a5; font-size:12px; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; }}
  .badge.pass {{ background:rgba(34,197,94,.16); color:var(--pass); }}
  .badge.fail {{ background:rgba(239,68,68,.16); color:var(--fail); }}
  .bar-wrap {{ display:flex; align-items:center; justify-content:flex-end; gap:8px; }}
  .bar {{ height:8px; background:linear-gradient(90deg,#0ea5e9,#38bdf8); border-radius:4px; min-width:2px; max-width:90px; }}
</style>
</head>
<body>
  <h1>Snapmaker Orca 性能测试报告（Models.zip 用例包）</h1>
  <div class="meta">
    生成时间：{html.escape(meta['generated'])} ｜ 设备：<code>{html.escape(meta['hostname'])}</code>（{html.escape(meta['cpu'])} / {meta['ram_gb']}GB）<br>
    被测程序：<code>{html.escape(meta['exe'])}</code>（CLI 无头模式：加载 + 第 1 盘切片 + G-code 导出 + 刀路校验）<br>
    样本目录：<code>{html.escape(meta['source_dir'])}</code>
  </div>

  <div class="cards">
    <div class="card"><div class="k">执行用例</div><div class="v">{len(rows)}</div></div>
    <div class="card"><div class="k">通过 (PASS)</div><div class="v pass">{len(passed)}</div></div>
    <div class="card"><div class="k">失败 (FAIL)</div><div class="v fail">{len(failed)}</div></div>
    <div class="card"><div class="k">耗时中位数</div><div class="v">{med}s</div></div>
    <div class="card"><div class="k">耗时 P90</div><div class="v">{p90}s</div></div>
    <div class="card"><div class="k">峰值工作集内存</div><div class="v">{max_ws:.0f} MB</div></div>
    <div class="card"><div class="k">总计耗时</div><div class="v">{total_s}s</div></div>
  </div>

  <div class="toolbar">
    <input id="q" placeholder="搜索文件名 / ID / 机型..." oninput="filterRows()">
    <button class="active" onclick="setFilter('all', this)">全部 ({len(rows)})</button>
    <button onclick="setFilter('pass', this)">仅通过 ({len(passed)})</button>
    <button onclick="setFilter('fail', this)">仅失败 ({len(failed)})</button>
  </div>

  <div class="table-wrap">
    <table id="tbl">
      <thead>
        <tr>
          <th>ID</th><th>文件名</th><th>来源机型</th><th>盘数</th><th>模型(MB)</th>
          <th>状态</th><th>切片+导出耗时</th><th>峰值CPU</th><th>峰值内存(MB)</th>
          <th>G-code(MB)</th><th>运动段数</th><th>失败/备注</th>
        </tr>
      </thead>
      <tbody>
        {"".join(trs)}
      </tbody>
    </table>
  </div>

<script>
let statusFilter = 'all';
function setFilter(st, btn) {{
  statusFilter = st;
  document.querySelectorAll('.toolbar button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  filterRows();
}}
function filterRows() {{
  const kw = document.getElementById('q').value.trim().toLowerCase();
  document.querySelectorAll('#tbl tbody tr').forEach(tr => {{
    const okStatus = (statusFilter === 'all') || (tr.dataset.status === statusFilter);
    const okKw = !kw || tr.textContent.toLowerCase().includes(kw);
    tr.style.display = (okStatus && okKw) ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""
    path.write_text(doc, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=DEFAULT_EXE)
    ap.add_argument("--limit", type=int, default=0, help="最多跑前 N 条（0=全部）")
    ap.add_argument("--ids", default=None, help="指定用例 ID，逗号分隔")
    ap.add_argument("--max-mb", type=float, default=0, help="跳过大于该体积(MB)的模型（0=不限）")
    ap.add_argument("--timeout", type=int, default=120, help="单用例超时秒数")
    ap.add_argument("--keep-gcode", action="store_true")
    ap.add_argument("--out-prefix", default=None)
    args = ap.parse_args()

    src, cases = get_export_cases()
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        cases = [c for c in cases if c["id"] in want]
    if args.max_mb > 0:
        cases = [c for c in cases if (c.get("size_mb") or 0) <= args.max_mb]
    if args.limit > 0:
        cases = cases[:args.limit]

    fp = envfp.collect()
    work_dir = PROJECT_ROOT / "data" / "cache" / f"cli_batch_{time.strftime('%Y%m%d_%H%M%S')}"
    work_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    for idx, c in enumerate(cases, start=1):
        p = src / c["file"]
        print(f"[{idx}/{len(cases)}] {c['id']} ({c['printer']}, {c['size_mb']}MB, {c['plates']}盘) {c['file']} ...",
              flush=True)
        r = run_one(args.exe, c, p, work_dir, args.timeout, args.keep_gcode)
        rows.append(r)
        st = "PASS" if r["ok"] else "FAIL"
        print(f"    -> {st} {r['duration_s']}s | CPU={r['cpu_peak_pct']}% | WS={r['ws_peak_mb']}MB | "
              f"gcode={r['gcode_mb']}MB ({r['motion_segments']}段) {r['reason']}", flush=True)

    if not args.keep_gcode:
        shutil.rmtree(work_dir, ignore_errors=True)

    ts = time.strftime("%Y%m%d_%H%M%S")
    prefix = Path(args.out_prefix) if args.out_prefix else (
        PROJECT_ROOT / "data" / "reports" / f"models_cli_report_{ts}"
    )
    meta = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "hostname": fp.hostname,
        "cpu": fp.cpu,
        "ram_gb": fp.ram_total_gb,
        "exe": args.exe,
        "source_dir": str(src),
    }
    html_p = prefix.with_suffix(".html")
    csv_p = prefix.with_suffix(".csv")
    md_p = prefix.with_suffix(".md")
    json_p = prefix.with_suffix(".json")
    write_html(rows, meta, html_p)
    write_csv(rows, csv_p)
    write_markdown(rows, meta, md_p)
    json_p.write_text(json.dumps({"meta": meta, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n报告已生成:\n  HTML: {html_p}\n  CSV : {csv_p}\n  MD  : {md_p}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
