"""单 run / 小批量报告渲染 —— 报告层（方案 6.2）。

单跑（run --scenario Sx）只落原始数据；交付与归档需要一份自包含快照：
耗时、产物校验、环境自检、计时事件、失败原因。本模块把
data/runs/<run_id>/ 渲染为 Markdown 或自包含 HTML（内联样式，单文件）。

用法：
  run.bat report --run-ids <id,…> --out data/reports/<id>.html
  run.bat report --run-ids <id,…> --format md      # 默认落到 data/reports/report_<ts>.md
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from orca_perf.config import PROJECT_ROOT
from orca_perf.report.aggregate import aggregate


@dataclass
class RunData:
    run_id: str
    dir: Path
    meta: dict = field(default_factory=dict)
    result: dict = field(default_factory=dict)
    events: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return (self.result.get("duration_ms") is not None
                and not self.result.get("failure"))

    @property
    def status(self) -> str:
        return "PASS" if self.ok else "FAIL"


def load_runs(runs_root: Path, run_ids: list[str] | None = None) -> list[RunData]:
    """读取 run 目录；run_ids 给定时按给定顺序（缺失目录跳过）。"""
    root = Path(runs_root)
    if run_ids:
        dirs = [root / r for r in run_ids if (root / r).is_dir()]
    else:
        dirs = sorted(d for d in root.iterdir() if d.is_dir()) if root.exists() else []
    out: list[RunData] = []
    for d in dirs:
        rd = RunData(run_id=d.name, dir=d)
        for name, attr in (("meta.json", "meta"), ("result.json", "result")):
            p = d / name
            if p.exists():
                try:
                    setattr(rd, attr, json.loads(p.read_text(encoding="utf-8")))
                except json.JSONDecodeError:
                    pass
        ep = d / "events.jsonl"
        if ep.exists():
            for line in ep.read_text(encoding="utf-8").splitlines():
                try:
                    rd.events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        out.append(rd)
    return out


# ---------------------------------------------------------------------------
# 渲染辅助

def _ms(v) -> str:
    return f"{float(v):.1f} ms" if v is not None else "—"


def _product_summary(result: dict) -> str:
    m = result.get("metrics") or {}
    if m.get("out_path"):
        size = m.get("size_mb")
        seg = m.get("motion_segments")
        end = "，结束标记 OK" if m.get("has_end_mark") else ""
        return f"`{Path(str(m['out_path'])).name}` {size}MB / {seg} 运动段{end}"
    if m.get("median_fps") is not None:
        return f"{m['median_fps']} FPS（1% low {m.get('fps_1pct_low')}）"
    if m.get("end_evidence"):
        return f"终点证据：{m['end_evidence']}"
    return "—"


def _metric_rows(result: dict) -> list[tuple[str, str]]:
    """展开 metrics 为便于阅读的键值行（嵌套 dict 用点号）。"""
    rows: list[tuple[str, str]] = []

    def walk(prefix: str, val) -> None:
        if isinstance(val, dict):
            for k, v in val.items():
                walk(f"{prefix}.{k}" if prefix else str(k), v)
        elif isinstance(val, list):
            rows.append((prefix, json.dumps(val, ensure_ascii=False)[:200]))
        else:
            rows.append((prefix, "—" if val is None else str(val)))

    for k, v in (result.get("metrics") or {}).items():
        walk(str(k), v)
    return rows


def _meta_rows(rd: RunData) -> list[tuple[str, str]]:
    m = rd.meta or {}
    fp = m.get("fingerprint") or {}
    rows = [
        ("run_id", rd.run_id),
        ("场景 / 样本 / 缓存", f"{m.get('scenario', '?')} / {m.get('sample') or '—'} / "
                             f"{m.get('cache_mode', 'none')}"),
        ("设备 / 指纹", f"{m.get('device_id') or m.get('hostname') or '—'} / "
                      f"{m.get('fingerprint_id') or '—'}"),
        ("系统", fp.get("os", "—")),
        ("CPU / 内存", f"{fp.get('cpu', '—')} / {fp.get('ram_total_gb', '—')}GB"),
        ("被测版本", _version(m.get("orca_version"))),
        ("执行人", m.get("operator") or "—"),
        ("重复序号", str(m.get("repeat_index", 0))),
    ]
    if m.get("cold_prep"):
        cp = m["cold_prep"]
        rows.append(("冷态准备", f"{cp.get('method')}（ok={cp.get('ok')}）"
                             f"{' ' + cp.get('hint', '') if cp.get('hint') else ''}"))
    if m.get("fingerprint_drift"):
        rows.append(("指纹漂移", "；".join(map(str, m["fingerprint_drift"]))))
    return rows


def _version(v) -> str:
    if not v:
        return "—"
    if isinstance(v, dict):
        for k in ("version", "tag", "name"):
            if v.get(k):
                return str(v[k])
        return json.dumps(v, ensure_ascii=False)[:80]
    return str(v)


def _event_rows(rd: RunData) -> list[tuple[str, str, str]]:
    rows = []
    for e in rd.events:
        rows.append((str(e.get("name", "")), str(e.get("detail", "")),
                     f"{float(e.get('t_perf', 0)):.3f}"))
    return rows


def _overview(rd: RunData) -> str:
    m = rd.meta or {}
    return f"{m.get('scenario', '?')}/{m.get('sample') or '—'}/{m.get('cache_mode', 'none')}"


# ---------------------------------------------------------------------------
# Markdown

def render_markdown(runs: list[RunData], rows: list[dict]) -> str:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    host = next((r.meta.get("hostname") for r in runs if r.meta.get("hostname")), "—")
    passed = sum(1 for r in runs if r.ok)
    lines = [f"# Orca 性能测试报告（{ts}）", "",
             f"- 执行机：`{host}`　run 数：{len(runs)}（PASS {passed} / FAIL {len(runs) - passed}）",
             f"- 数据来源：`data/runs/`；本报告由 `run.bat report` 生成，数值均为原始值", ""]

    lines += ["## 汇总", "", "| run_id | 场景/样本/缓存 | 耗时 | 状态 | 产物/说明 |",
              "|---|---|---|---|---|"]
    for rd in runs:
        lines.append(f"| `{rd.run_id}` | {_overview(rd)} | "
                     f"{_ms(rd.result.get('duration_ms'))} | {rd.status} | "
                     f"{_product_summary(rd.result)} |")

    if rows:
        lines += ["", "## 聚合统计（同场景/样本/缓存分组）", "",
                  "| 场景 | 样本 | 缓存 | n | 中位数 | P90 | CV | 事件齐全 |",
                  "|---|---|---|---|---|---|---|---|"]
        for r in rows:
            cv = "—" if r["cv_pct"] is None else f"{r['cv_pct']}%"
            lines.append(f"| {r['scenario']} | {r['sample'] or '—'} | {r['cache']} | "
                         f"{r['n']} | {_ms(r['median_ms'])} | {_ms(r['p90_ms'])} | "
                         f"{cv} | {'是' if r['events_complete'] else '否'} |")

    for rd in runs:
        lines += ["", f"## {rd.run_id}（{rd.status}）", "", "### 元数据", "",
                  "| 项 | 值 |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in _meta_rows(rd)]
        if rd.meta.get("precheck_summary"):
            lines += ["", "### 环境自检", "", "```", rd.meta["precheck_summary"], "```"]
        if rd.events:
            lines += ["", "### 计时事件", "", "| 事件 | 说明 | t_perf(s) |", "|---|---|---|"]
            lines += [f"| {n} | {d} | {t} |" for n, d, t in _event_rows(rd)]
        if rd.result.get("metrics"):
            lines += ["", "### 结果指标", "", "| 指标 | 值 |", "|---|---|"]
            lines += [f"| {k} | {v} |" for k, v in _metric_rows(rd.result)]
        if rd.result.get("failure"):
            lines += ["", "### 失败原因", "", "```", str(rd.result["failure"]), "```"]
        if rd.meta.get("notes"):
            lines += ["", "### 备注", "", str(rd.meta["notes"])]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# HTML（自包含，内联样式）

_CSS = """
body{font-family:"Segoe UI","Microsoft YaHei",sans-serif;max-width:1100px;
margin:32px auto;padding:0 20px;color:#24292f;line-height:1.55}
h1{font-size:24px;border-bottom:1px solid #d0d7de;padding-bottom:8px}
h2{font-size:19px;margin-top:28px;border-bottom:1px solid #eaeef2;padding-bottom:4px}
h3{font-size:15px;margin-top:20px}
table{border-collapse:collapse;margin:8px 0;font-size:13px}
th,td{border:1px solid #d0d7de;padding:5px 10px;text-align:left;vertical-align:top}
th{background:#f6f8fa;font-weight:600}
code{background:#f6f8fa;padding:1px 5px;border-radius:3px;font-size:12px}
pre{background:#f6f8fa;border:1px solid #eaeef2;border-radius:5px;padding:10px;
overflow-x:auto;font-size:12px;white-space:pre-wrap}
.pass{color:#1a7f37;font-weight:600}
.fail{color:#cf222e;font-weight:600}
.muted{color:#57606a}
.kv{display:flex;gap:24px;flex-wrap:wrap;margin:8px 0}
.kv div{background:#f6f8fa;border-radius:5px;padding:6px 12px;font-size:13px}
"""


def _h(v) -> str:
    return escape(str(v))


def _status_html(rd: RunData) -> str:
    cls = "pass" if rd.ok else "fail"
    return f'<span class="{cls}">{rd.status}</span>'


def render_html(runs: list[RunData], rows: list[dict]) -> str:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    host = next((r.meta.get("hostname") for r in runs if r.meta.get("hostname")), "—")
    passed = sum(1 for r in runs if r.ok)
    parts = [
        "<!DOCTYPE html>", '<html lang="zh-CN"><head><meta charset="utf-8">',
        f"<title>Orca 性能测试报告 {_h(ts)}</title><style>{_CSS}</style></head><body>",
        f"<h1>Orca 性能测试报告</h1>",
        f'<div class="kv"><div>生成时间：{_h(ts)}</div><div>执行机：{_h(host)}</div>'
        f'<div>run 数：{len(runs)}</div>'
        f'<div>PASS：<span class="pass">{passed}</span> / '
        f'FAIL：<span class="fail">{len(runs) - passed}</span></div></div>',
        '<p class="muted">数据来源 data/runs/；数值均为原始值，本报告由 run.bat report 生成。</p>',
        "<h2>汇总</h2><table><thead><tr><th>run_id</th><th>场景/样本/缓存</th>"
        "<th>耗时</th><th>状态</th><th>产物/说明</th></tr></thead><tbody>",
    ]
    for rd in runs:
        parts.append(f"<tr><td><code>{_h(rd.run_id)}</code></td>"
                     f"<td>{_h(_overview(rd))}</td>"
                     f"<td>{_h(_ms(rd.result.get('duration_ms')))}</td>"
                     f"<td>{_status_html(rd)}</td>"
                     f"<td>{_h(_product_summary(rd.result))}</td></tr>")
    parts.append("</tbody></table>")

    if rows:
        parts.append("<h2>聚合统计（同场景/样本/缓存分组）</h2><table><thead><tr>"
                     "<th>场景</th><th>样本</th><th>缓存</th><th>n</th><th>中位数</th>"
                     "<th>P90</th><th>CV</th><th>事件齐全</th></tr></thead><tbody>")
        for r in rows:
            cv = "—" if r["cv_pct"] is None else f"{r['cv_pct']}%"
            parts.append(f"<tr><td>{_h(r['scenario'])}</td><td>{_h(r['sample'] or '—')}</td>"
                         f"<td>{_h(r['cache'])}</td><td>{r['n']}</td>"
                         f"<td>{_h(_ms(r['median_ms']))}</td>"
                         f"<td>{_h(_ms(r['p90_ms']))}</td>"
                         f"<td>{_h(cv)}</td>"
                         f"<td>{'是' if r['events_complete'] else '否'}</td></tr>")
        parts.append("</tbody></table>")

    for rd in runs:
        parts.append(f"<h2>{_h(rd.run_id)}（{_status_html(rd)}）</h2>")
        parts.append("<h3>元数据</h3><table><tbody>")
        for k, v in _meta_rows(rd):
            parts.append(f"<tr><th>{_h(k)}</th><td>{_h(v)}</td></tr>")
        parts.append("</tbody></table>")
        if rd.meta.get("precheck_summary"):
            parts.append(f"<h3>环境自检</h3><pre>{_h(rd.meta['precheck_summary'])}</pre>")
        if rd.events:
            parts.append("<h3>计时事件</h3><table><thead><tr><th>事件</th><th>说明</th>"
                         "<th>t_perf(s)</th></tr></thead><tbody>")
            for n, d, t in _event_rows(rd):
                parts.append(f"<tr><td>{_h(n)}</td><td>{_h(d)}</td><td>{_h(t)}</td></tr>")
            parts.append("</tbody></table>")
        if rd.result.get("metrics"):
            parts.append("<h3>结果指标</h3><table><tbody>")
            for k, v in _metric_rows(rd.result):
                parts.append(f"<tr><th>{_h(k)}</th><td>{_h(v)}</td></tr>")
            parts.append("</tbody></table>")
        if rd.result.get("failure"):
            parts.append(f'<h3 class="fail">失败原因</h3>'
                         f"<pre>{_h(rd.result['failure'])}</pre>")
        if rd.meta.get("notes"):
            parts.append(f"<h3>备注</h3><pre>{_h(rd.meta['notes'])}</pre>")
    parts.append("</body></html>")
    return "\n".join(parts) + "\n"


# ---------------------------------------------------------------------------
# 入口

def write_report(runs_root: Path, run_ids: list[str] | None,
                 out: Path | None = None, fmt: str | None = None) -> Path:
    """渲染并写入报告；fmt 缺省按 out 后缀（.html/.md），再缺省 markdown。"""
    runs = load_runs(runs_root, run_ids)
    if not runs:
        raise FileNotFoundError(f"未找到可报告的 run（{runs_root}，run_ids={run_ids}）")
    rows = aggregate(Path(runs_root), run_ids)
    fmt = (fmt or (out.suffix.lstrip(".") if out else "md")).lower()
    if fmt in ("htm", "html"):
        content, ext = render_html(runs, rows), "html"
    else:
        content, ext = render_markdown(runs, rows), "md"
    if out is None:
        out = PROJECT_ROOT / "data" / "reports" / f"report_{time.strftime('%Y%m%d_%H%M%S')}.{ext}"
    out = Path(out)
    if out.suffix.lstrip(".").lower() != ext:
        out = out.with_suffix("." + ext)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    return out
