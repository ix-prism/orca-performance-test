# -*- coding: utf-8 -*-
"""Build minimalist pure-white offline Performance Dashboard (View Tabs + Per-Option Checkboxes)."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import time
from pathlib import Path
from typing import Any

import yaml

FORK_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HISTORY = FORK_ROOT / "data" / "perf_store" / "perf_history.json"
_ENV_MODELS_ROOT = os.environ.get("ORCA_PERF_MODELS_ROOT")
DEFAULT_CATALOG = (
    (Path(_ENV_MODELS_ROOT) / "catalog" / "real_cases.json")
    if _ENV_MODELS_ROOT
    else (FORK_ROOT.parent / "3mf-test-models" / "catalog" / "real_cases.json")
)
FALLBACK_CATALOG = FORK_ROOT.parent.parent / "3mf-test-models" / "catalog" / "real_cases.json"
DEFAULT_SAMPLES_YAML = FORK_ROOT / "config" / "samples.yaml"
DEFAULT_OUT = FORK_ROOT / "data" / "reports" / "Snapmaker_Orca_AB性能看板.html"

KEEP_ROW_KEYS: tuple[str, ...] = (
    "id", "file", "repo_path", "format", "printer", "plates", "objects", "triangles", "model_mb",
    "ok", "fail_stage", "config_mode", "preset_check",
    "s2_load_s", "step_param_dialog", "step_dialog_ms",
    "s3_slice_s", "gcode_gen_s", "s4_export_s",
    "total_s2_s4_s", "idle_private_mb", "post_load_private_mb", "s2_private_peak_mb",
    "s3_private_peak_mb", "s4_private_peak_mb", "private_peak_mb", "ws_peak_mb",
    "cpu_peak_pct", "gcode_mb", "motion_segments", "export_mb_s",
    "gcode_gen_priv_delta_mb", "reason",
)


def _compact_build(b: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": b.get("schema_version", "2.0"),
        "dataset": b.get("dataset") or "",
        "build_id": b["build_id"],
        "display_name": b.get("display_name") or b["build_id"],
        "order_ts": b.get("order_ts") or "",
        "collected_at": b.get("collected_at") or "",
        "tags": list(b.get("tags") or []),
        "notes": b.get("notes") or "",
        "env": b.get("env") or {},
        "binary": b.get("binary") or {},
        "coverage": b.get("coverage") or {},
        "scenarios": b.get("scenarios") or {},
        "models": [
            {k: r.get(k) for k in KEEP_ROW_KEYS if k in r}
            for r in (b.get("models") or [])
        ],
    }


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__PAGE_TITLE__</title>
<style>
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; background: #FFFFFF; color: #111827;
    font-family: -apple-system, BlinkMacSystemFont, "Microsoft YaHei", "PingFang SC", sans-serif;
    font-size: 14px; line-height: 1.55; -webkit-font-smoothing: antialiased;
  }
  body.drag-over::after {
    content: "松开即可导入 JSON 到看板";
    position: fixed; inset: 16px; z-index: 99; background: rgba(255,255,255,0.96);
    border: 2px dashed #10B981; border-radius: 12px; display: flex; align-items: center;
    justify-content: center; font-size: 18px; font-weight: 700; color: #059669;
  }

  .topbar {
    position: sticky; top: 0; z-index: 30;
    background: rgba(255,255,255,0.98); backdrop-filter: blur(6px);
    border-bottom: 1px solid #E5E7EB;
  }
  .topbar-inner {
    max-width: 1120px; margin: 0 auto; padding: 12px 28px;
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 14px;
  }
  .brand-row { display: flex; flex-wrap: wrap; align-items: center; gap: 16px; }
  .brand { font-size: 16px; font-weight: 700; color: #111827; letter-spacing: -0.01em; }
  .seg-tabs {
    display: inline-flex; background: #F3F4F6; border-radius: 8px; padding: 3px; gap: 3px;
  }
  .seg-tab {
    border: none; background: transparent; color: #4B5563; border-radius: 6px;
    padding: 6px 14px; font-size: 13.5px; font-weight: 500; cursor: pointer;
  }
  .seg-tab:hover { color: #111827; }
  .seg-tab.active {
    background: #FFFFFF; color: #111827; font-weight: 700;
    box-shadow: 0 1px 2px rgba(0,0,0,0.06);
  }

  .ctrl-group { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
  .ctrl-label { font-size: 13px; color: #6B7280; }
  select.ver-sel {
    border: 1px solid #D1D5DB; border-radius: 7px; padding: 6px 10px;
    font-size: 13.5px; font-weight: 600; color: #111827; background: #FFFFFF; cursor: pointer;
  }
  .btn {
    border: 1px solid #D1D5DB; background: #FFFFFF; color: #374151;
    border-radius: 7px; padding: 6px 12px; font-size: 13px; font-weight: 500; cursor: pointer;
  }
  .btn:hover { border-color: #9CA3AF; color: #111827; background: #F9FAFB; }
  .btn-xs { padding: 4px 10px; font-size: 12px; border-radius: 6px; }

  .pill {
    display: inline-flex; align-items: center; padding: 4px 11px;
    border-radius: 999px; font-size: 12.5px; font-weight: 700;
  }
  .pill-pass { background: #ECFDF5; color: #059669; border: 1px solid #A7F3D0; }
  .pill-reg { background: #FEF2F2; color: #DC2626; border: 1px solid #FECACA; }
  .pill-fp { background: #F8FAFC; color: #475569; border: 1px solid #E2E8F0; font-weight: 500; }
  .pill-fp.warn { background: #FFFBEB; color: #B45309; border-color: #FDE68A; }

  .page { max-width: 1120px; margin: 0 auto; padding: 24px 28px 68px; background: #FFFFFF; }
  .view-panel { display: none; }
  .view-panel.active { display: block; }

  h2 {
    margin: 32px 0 14px; padding-bottom: 8px; border-bottom: 1px solid #E5E7EB;
    font-size: 17px; font-weight: 700; color: #111827;
  }
  .bar-row {
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 12px; margin-bottom: 16px;
  }

  .kpi-strip {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px;
    padding: 16px 0 22px; border-bottom: 1px solid #E5E7EB;
  }
  .kpi-item { padding-right: 12px; border-right: 1px solid #F3F4F6; }
  .kpi-item:last-child { border-right: none; }
  .kpi-k { font-size: 13px; color: #6B7280; margin-bottom: 6px; }
  .kpi-v { font-size: 21px; font-weight: 700; font-variant-numeric: tabular-nums; color: #111827; line-height: 1.25; }
  .kpi-s { font-size: 13px; margin-top: 5px; font-weight: 600; }
  .good { color: #059669; }
  .bad { color: #DC2626; }
  .warn-c { color: #D97706; }
  .muted { color: #6B7280; font-weight: 400; }

  .tabs { display: inline-flex; gap: 6px; flex-wrap: wrap; }
  .tab {
    background: #FFFFFF; border: 1px solid #E5E7EB; color: #4B5563;
    border-radius: 999px; padding: 5px 13px; font-size: 13px; cursor: pointer;
  }
  .tab:hover { border-color: #9CA3AF; color: #111827; }
  .tab.active { background: #111827; border-color: #111827; color: #FFFFFF; font-weight: 600; }
  .tab:disabled { opacity: 0.4; cursor: not-allowed; }

  .chk-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .chk-chip {
    display: inline-flex; align-items: center; gap: 6px;
    border: 1px solid #E5E7EB; border-radius: 6px; padding: 4px 10px;
    font-size: 12.5px; color: #1F2937; background: #FFFFFF; cursor: pointer; user-select: none;
  }
  .chk-chip:hover { border-color: #CBD5E1; background: #F9FAFB; }
  .chk-chip.off { opacity: 0.45; }
  .chk-chip input[type="checkbox"] {
    width: 14px; height: 14px; margin: 0; cursor: pointer; accent-color: #111827;
  }
  .chk-dot { width: 9px; height: 9px; border-radius: 2px; display: inline-block; flex-shrink: 0; }

  .table-wrap { overflow-x: auto; border-top: 1px solid #E5E7EB; }
  table { width: 100%; border-collapse: collapse; font-size: 13.5px; font-variant-numeric: tabular-nums; }
  th, td { padding: 10px 12px; border-bottom: 1px solid #F1F5F9; text-align: left; white-space: nowrap; }
  th { color: #6B7280; font-weight: 600; font-size: 13px; border-bottom: 1px solid #E5E7EB; }
  th.sort { cursor: pointer; user-select: none; }
  th.sort:hover { color: #111827; }

  .charts-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; margin: 14px 0 8px; }
  .charts-grid.single-col { grid-template-columns: 1fr; }
  .chart-box { border: 1px solid #E5E7EB; border-radius: 10px; padding: 14px 16px 10px; background: #FFFFFF; }
  .chart-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }
  .chart-title { font-size: 14px; font-weight: 700; color: #111827; }
  .chart-opts { margin-bottom: 8px; }
  .chart-empty { padding: 56px 16px; text-align: center; font-size: 13.5px; color: #6B7280; }
  .chart-empty.good { color: #059669; font-weight: 600; }

  .evo-box { border: 1px solid #E5E7EB; border-radius: 10px; padding: 16px 18px 12px; background: #FFFFFF; margin-bottom: 18px; }
  .evo-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 10px; }
  .evo-title { font-size: 15px; font-weight: 700; color: #111827; }
  .svg-tip {
    display: none; position: fixed; z-index: 60; pointer-events: none;
    background: #111827; color: #FFFFFF; font-size: 12.5px; line-height: 1.5;
    padding: 8px 12px; border-radius: 8px; box-shadow: 0 8px 20px rgba(0,0,0,0.16);
    max-width: 280px; font-variant-numeric: tabular-nums;
  }

  .compare-list { border-top: 1px solid #E5E7EB; }
  .row {
    display: grid; grid-template-columns: minmax(220px, 1.3fr) minmax(240px, 1.8fr) 104px;
    align-items: center; gap: 20px; padding: 12px 4px; border-bottom: 1px solid #F1F5F9; cursor: pointer;
  }
  .row:hover { background: #FAFAFA; }
  .row-total { border-top: 1px solid #E5E7EB; border-bottom: 1px solid #E5E7EB; padding: 14px 4px; cursor: default; }
  .row-total:hover { background: #FFFFFF; }
  .m-name { font-size: 14px; font-weight: 600; color: #111827; }
  .m-scene { font-size: 12.5px; color: #6B7280; margin-top: 2px; }
  .col-bars { display: flex; flex-direction: column; gap: 5px; }
  .bar-line { display: grid; grid-template-columns: 18px 1fr 86px; align-items: center; gap: 10px; }
  .tag-old, .tag-new { font-size: 12px; color: #9CA3AF; text-align: center; }
  .tag-new { color: #059669; font-weight: 700; }
  .track { height: 8px; width: 100%; background: #F3F4F6; border-radius: 4px; overflow: hidden; }
  .fill-old { height: 100%; background: #CBD5E1; border-radius: 4px; }
  .fill-new { height: 100%; background: #10B981; border-radius: 4px; }
  .fill-new.reg { background: #EF4444; }
  .val-old { font-size: 13px; color: #6B7280; text-align: right; }
  .val-new { font-size: 13.5px; font-weight: 600; color: #111827; text-align: right; }
  .tot-compare { font-size: 14px; color: #4B5563; }
  .tot-compare strong { color: #111827; }
  .col-delta { text-align: right; }
  .delta-pct { font-size: 14px; font-weight: 700; color: #059669; }
  .delta-pct.warn { color: #6B7280; }
  .delta-pct.bad { color: #DC2626; }
  .delta-abs { font-size: 12px; color: #6B7280; }
  .dbar {
    position: relative; width: 82px; height: 5px; background: #F1F5F9;
    border-radius: 3px; margin-top: 5px; overflow: hidden;
  }
  .dbar-r { margin-left: auto; }
  .dbar-mid {
    position: absolute; left: 50%; top: 0; bottom: 0; width: 1px;
    background: #CBD5E1; transform: translateX(-0.5px); z-index: 2;
  }
  .dbar-fill { position: absolute; top: 0; bottom: 0; border-radius: 2px; }
  .dbar-good { left: 50%; background: #10B981; }
  .dbar-bad { right: 50%; background: #EF4444; }
  .drawer {
    display: none; grid-column: 1 / -1; background: #F8FAFC; border: 1px solid #E5E7EB;
    border-radius: 8px; padding: 10px 14px; font-size: 12.5px; color: #374151;
  }
  .row.open .drawer { display: flex; flex-wrap: wrap; gap: 16px; }

  .cov-strip { display: flex; flex-wrap: wrap; gap: 12px; margin: 10px 0 16px; }
  .cov-card { border: 1px solid #E5E7EB; border-radius: 8px; padding: 10px 14px; font-size: 13px; background: #FFFFFF; min-width: 210px; }
  .cov-bar { height: 6px; background: #F1F5F9; border-radius: 3px; overflow: hidden; margin-top: 7px; }
  .cov-fill { height: 100%; background: #2563EB; }
  .badge-ok { display: inline-block; padding: 3px 8px; border-radius: 5px; font-size: 12px; font-weight: 600; background: #ECFDF5; color: #059669; border: 1px solid #A7F3D0; }
  .badge-pending { display: inline-block; padding: 3px 8px; border-radius: 5px; font-size: 12px; color: #94A3B8; background: #F8FAFC; border: 1px solid #E2E8F0; }
  .tag-badge { display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: 11px; font-weight: 600; background: #EFF6FF; color: #1D4ED8; border: 1px solid #BFDBFE; margin-left: 6px; }
  .tag-badge.anchor { background: #ECFDF5; color: #059669; border-color: #A7F3D0; }

  .search-input { border: 1px solid #D1D5DB; border-radius: 7px; padding: 6px 11px; font-size: 13px; width: 230px; background: #FFFFFF; color: #111827; }
  details { border-top: 1px solid #E5E7EB; border-bottom: 1px solid #E5E7EB; margin-top: 26px; }
  summary { padding: 13px 2px; font-size: 14px; font-weight: 600; color: #374151; cursor: pointer; }
  .note { font-size: 13px; color: #6B7280; line-height: 1.65; margin: 0 0 10px; }
  code { font-family: Consolas, monospace; font-size: 12px; background: #F8FAFC; padding: 2px 6px; border-radius: 4px; border: 1px solid #E2E8F0; }
  pre.cmd {
    background: #F8FAFC; border: 1px solid #E5E7EB; border-radius: 8px; padding: 11px 14px;
    font-family: Consolas, monospace; font-size: 12px; color: #1F2937; overflow-x: auto; margin: 8px 0 14px;
  }
  footer { margin-top: 24px; font-size: 12px; color: #9CA3AF; text-align: right; }

  @media (max-width: 860px) {
    .kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .charts-grid { grid-template-columns: 1fr; }
    .row { grid-template-columns: 1fr; gap: 10px; }
    .col-delta { text-align: left; display: flex; gap: 10px; }
  }
</style>
</head>
<body>
<nav class="topbar">
  <div class="topbar-inner">
    <div class="brand-row">
      <span class="brand">__BRAND_TITLE__</span>
      <div class="seg-tabs" id="main-tabs">
        <button class="seg-tab active" data-view="ab">版本 A/B 对比</button>
        <button class="seg-tab" data-view="evo">历史趋势</button>
        <button class="seg-tab" data-view="cov">测试覆盖</button>
      </div>
    </div>
    <div class="ctrl-group">
      <select class="ver-sel" id="sel-dataset" style="display:none" title="切换展示数据集"></select>
      <button class="btn" id="btn-import" title="支持拖入或选择 perf_history / build / gui_*.json">+ 导入 JSON</button>
      <button class="btn" id="btn-export-hist" title="下载当前合集 perf_history.json">导出数据</button>
      <input type="file" id="file-input" accept=".json" multiple hidden>
    </div>
  </div>
</nav>

<main class="page">
  <!-- View 1: 版本 A/B 对比 -->
  <section class="view-panel active" id="view-ab">
    <div class="bar-row">
      <div class="ctrl-group">
        <span class="ctrl-label">版本 A</span>
        <select class="ver-sel" id="sel-a"></select>
        <button class="btn" id="btn-swap" title="交换 A/B">⇄</button>
        <span class="ctrl-label">版本 B</span>
        <select class="ver-sel" id="sel-b"></select>
      </div>
      <div class="ctrl-group">
        <span class="pill pill-pass" id="verdict-pill">PASS</span>
        <span class="pill pill-fp" id="fp-pill">同机对比</span>
      </div>
    </div>

    <section class="kpi-strip" id="kpi-strip"></section>

    <h2 id="stage-heading">各阶段对比（S1 → S5）</h2>
    <div class="table-wrap">
      <table>
        <thead><tr><th>阶段</th><th id="th-a">版本 A</th><th id="th-b">版本 B</th><th>变化</th><th>结论</th></tr></thead>
        <tbody id="stage-tbody"></tbody>
      </table>
    </div>
    <div id="s6-detail-wrap" style="display:none;margin-top:16px;">
      <h2 style="margin-top:20px;">S6 高频对话框首帧响应明细 (ms)</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>对话框</th><th id="s6-th-a">版本 A</th><th id="s6-th-b">版本 B</th><th>变化</th><th>结论</th></tr></thead>
          <tbody id="s6-tbody"></tbody>
        </table>
      </div>
    </div>

    <h2>图表对比</h2>
    <div class="bar-row" id="ab-chart-toolbar" style="margin-bottom:10px;">
      <div class="chk-row" id="ab-chart-vis"></div>
      <div class="chk-row" id="ab-series-chks"></div>
    </div>
    <section class="charts-grid" id="charts-grid"></section>

    <h2>模型前后对比</h2>
    <div class="bar-row">
      <div class="tabs" id="metric-tabs">
        <button class="tab active" data-m="gen">G-code 生成</button>
        <button class="tab" data-m="s3">S3 切片</button>
        <button class="tab" data-m="s2">S2 加载</button>
        <button class="tab" data-m="s4">S4 导出</button>
        <button class="tab" data-m="priv">内存峰值</button>
        <button class="tab" data-m="memd">G-code 内存增加</button>
      </div>
      <div class="tabs" id="view-tabs">
        <button class="tab active" data-v="gain">Top 10 加速</button>
        <button class="tab" data-v="slow">Top 10 最耗时</button>
        <button class="tab" data-v="reg">变慢模型</button>
        <button class="tab" data-v="typ7" id="btn-typ7">7 典型样本</button>
        <button class="tab" data-v="all">全部</button>
      </div>
    </div>
    <div class="compare-list" id="compare-list"></div>

    <details id="full-tbl-details">
      <summary id="full-tbl-summary">展开全部样本明细（支持筛选、排序与导出 CSV）</summary>
      <div class="bar-row" style="margin-top:8px;">
        <div class="tabs" id="filter-tabs">
          <button class="tab active" data-f="all">全部</button>
          <button class="tab" data-f="Snapmaker U1">Snapmaker 原生</button>
          <button class="tab" data-f="Bambu Lab">Bambu 迁移</button>
          <button class="tab" data-f="imp">显著加速</button>
          <button class="tab" data-f="reg">变慢超标</button>
          <button class="tab" data-f="fail">失败模型</button>
        </div>
        <div class="ctrl-group">
          <input class="search-input" id="search-box" type="search" placeholder="搜索 ID 或文件名">
          <button class="btn" id="btn-csv">导出 CSV</button>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th class="sort" data-sk="id">模型</th>
              <th class="sort" data-sk="s2_a">S2 加载</th>
              <th class="sort" data-sk="s3_a">S3 切片</th>
              <th class="sort" data-sk="s3_pct">S3 Δ%</th>
              <th class="sort" data-sk="gen_a">G-code 生成</th>
              <th class="sort" data-sk="gen_pct">生成 Δ%</th>
              <th class="sort" data-sk="priv_a">内存峰值</th>
              <th class="sort" data-sk="priv_pct">内存 Δ%</th>
            </tr>
          </thead>
          <tbody id="full-tbody"></tbody>
        </table>
      </div>
    </details>
  </section>

  <!-- View 2: 历史趋势 -->
  <section class="view-panel" id="view-evo">
    <h2 style="margin-top:0;">多版本性能趋势</h2>
    <div class="bar-row">
      <div class="tabs" id="evo-tabs">
        <button class="tab active" data-em="index">总览趋势</button>
        <button class="tab" data-em="s3">S3 切片</button>
        <button class="tab" data-em="gen">G-code 生成</button>
        <button class="tab" data-em="s1">S1 启动</button>
        <button class="tab" data-em="s2s4">S2 &amp; S4</button>
        <button class="tab" data-em="priv">内存峰值</button>
        <button class="tab" data-em="model">单模型追踪</button>
      </div>
      <div class="ctrl-group">
        <select class="ver-sel" id="evo-model-sel" style="display:none;max-width:210px;"></select>
        <span class="ctrl-label">基准</span>
        <select class="ver-sel" id="evo-anchor"></select>
        <label class="chk-chip"><input type="checkbox" id="evo-fair" checked> 仅共有模型 <span class="muted" id="evo-fair-n"></span></label>
      </div>
    </div>

    <div class="bar-row" style="margin-bottom:12px;">
      <div class="chk-row" id="evo-ver-chks"></div>
    </div>

    <div class="evo-box" id="evo-chart-box">
      <div class="evo-head">
        <div class="evo-title" id="evo-chart-title"></div>
        <div class="chk-row" id="evo-series-chks"></div>
      </div>
      <div id="evo-chart"></div>
    </div>

    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>版本</th>
            <th>通过</th>
            <th>S1 启动</th>
            <th>S2 加载</th>
            <th>S3 切片</th>
            <th>G-code 生成</th>
            <th>S4 导出</th>
            <th>内存峰值</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody id="evo-tbody"></tbody>
      </table>
    </div>
  </section>

  <!-- View 3: 测试覆盖 -->
  <section class="view-panel" id="view-cov">
    <h2 style="margin-top:0;">S1–S7 测试项进度</h2>
    <div class="cov-strip" id="cov-strip"></div>
    <div class="bar-row">
      <div class="tabs" id="cov-tabs">
        <button class="tab active" data-cf="all">全部 (30)</button>
        <button class="tab" data-cf="measured">已测</button>
        <button class="tab" data-cf="pending">待补</button>
        <button class="tab" data-cf="P0">P0</button>
        <button class="tab" data-cf="P1">P1</button>
        <button class="tab" data-cf="P2">P2</button>
      </div>
    </div>
    <div class="table-wrap">
      <table>
        <thead id="cov-thead"></thead>
        <tbody id="cov-tbody"></tbody>
      </table>
    </div>

    <details>
      <summary>测试环境信息与数据更新命令</summary>
      <p class="note" id="meta-note"></p>
      <pre class="cmd">python scripts/perf_store.py add-build --build-id 250-198-xxxxxxx --from data/reports/new_run.json --rebuild-dashboard
python scripts/perf_store.py ingest-run --build-id 250-197-afbd2c2 --run-dir data/runs/&lt;run_id&gt; --rebuild-dashboard
python scripts/perf_store.py merge-slot --build-id 250-197-afbd2c2 --slot S5.idle_10min --json-file s5_idle.json --rebuild-dashboard
python scripts/perf_store.py validate</pre>
    </details>
  </section>

  <footer id="page-footer">离线单文件看板 · 生成时间：__NOW_STR__</footer>
</main>

<div class="svg-tip" id="svg-tip"></div>

<script>
const INIT = __PAYLOAD_JSON__;
const BUILDS = {};
let ORDER = [];

function sortOrder() {
  ORDER.sort((a, b) => {
    const ba = BUILDS[a] || {}, bb = BUILDS[b] || {};
    const ta = String(ba.order_ts || ''), tb = String(bb.order_ts || '');
    return ta !== tb ? ta.localeCompare(tb) : a.localeCompare(b);
  });
}

const TYPICAL7 = new Set(['GC042','GC078','GC051','GC002','GC071','GC067','GC004']);
const BASIC_CORE = new Set(['M1','M2','M3','M4','M5','M6','M7','M8','MB','MB_P1S']);
const S6_LABELS = {
  preferences: '偏好设置 (Preferences)',
  about: '关于 (About)',
  calib_temp: '温度塔校准 (Temp)',
  calib_pa: '压力提前校准 (PA)',
  calib_retraction: '回抽校准 (Retraction)',
  calib_max_flow: '最大流速校准 (Max Flow)',
};
const TIME_RED_PCT = Number((INIT.thresholds && INIT.thresholds.time_red_pct) || 8.0);
const MEM_RED_PCT = Number((INIT.thresholds && INIT.thresholds.mem_red_pct) || 5.0);
const MIN_ABS_S = Number((INIT.thresholds && INIT.thresholds.min_abs_s) || 0.5);

const METRIC_CFG = {
  gen:  { label:'G-code 生成耗时', unit:'s',  dec:2, ka:'gen_a',  kb:'gen_b',  kp:'gen_pct',  thresh:TIME_RED_PCT, needGen:true },
  s3:   { label:'S3 切片耗时',     unit:'s',  dec:2, ka:'s3_a',   kb:'s3_b',   kp:'s3_pct',   thresh:TIME_RED_PCT, needGen:false },
  s2:   { label:'S2 加载耗时',     unit:'s',  dec:2, ka:'s2_a',   kb:'s2_b',   kp:'s2_pct',   thresh:TIME_RED_PCT, needGen:false },
  s4:   { label:'S4 导出耗时',     unit:'s',  dec:2, ka:'s4_a',   kb:'s4_b',   kp:'s4_pct',   thresh:TIME_RED_PCT, needGen:false },
  priv: { label:'内存峰值',        unit:'MB', dec:1, ka:'priv_a', kb:'priv_b', kp:'priv_pct', thresh:MEM_RED_PCT, needGen:false },
  memd: { label:'G-code 内存增加', unit:'MB', dec:0, ka:'mem_a',  kb:'mem_b',  kp:'mem_pct',  thresh:MEM_RED_PCT, needGen:true },
};

let activeView = 'ab';
let idA = '', idB = '', anchorId = INIT.anchor_build_id || '';
let curEvo = 'index', curEvoModel = 'GC002', evoFair = true;
let curChart1 = 'bucket', curMetric = 'gen', curView = 'gain', curFilter = 'all', curQuery = '', sortKey = 'id', sortAsc = true;
let curCovFilter = 'all';

// Checkbox states (persisted across re-renders)
const evoBuildOff = {};         // { build_id: true }
const evoSeriesOff = {};        // { mode: { seriesId: true } }
const abChartVis = { c1: true, c2: true, c3: true, c4: true };
const abSeries = { showA: true, showB: true };
const abBucketOff = {};         // { '<5MB': true }
const abStageOff = {};          // { 'Idle': true }
const abHistOff = {};           // { '加速≥30%': true }

function initFromPayload() {
  (INIT.builds || []).forEach(b => {
    const id = b.build_id || b.id;
    BUILDS[id] = b;
    if (!ORDER.includes(id)) ORDER.push(id);
  });
  sortOrder();
  const dc = INIT.default_compare || [];
  idA = (dc[0] && BUILDS[dc[0]]) ? dc[0] : (ORDER[Math.max(0, ORDER.length - 2)] || ORDER[0] || '');
  idB = (dc[1] && BUILDS[dc[1]]) ? dc[1] : (ORDER[ORDER.length - 1] || '');
  if (!BUILDS[anchorId]) anchorId = ORDER[0] || '';
  const sampleCount = Math.max(...ORDER.map(id => (BUILDS[id].models || []).length), 0);
  if (sampleCount > 0 && sampleCount <= 20) {
    curView = 'all';
    document.querySelectorAll('#view-tabs .tab').forEach(x => x.classList.toggle('active', x.dataset.v === 'all'));
  }
}

function esc(s) { return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function pct(a, b) { return a ? ((b - a) / a * 100.0) : 0.0; }
function med(arr) {
  if (!arr.length) return 0;
  const s = [...arr].sort((x,y) => x - y), m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}
function pctl(arr, p) {
  if (!arr.length) return 0;
  const s = [...arr].sort((x,y) => x - y), idx = (s.length - 1) * p;
  const lo = Math.floor(idx), hi = Math.min(s.length - 1, lo + 1);
  return s[lo] + (s[hi] - s[lo]) * (idx - lo);
}
function sum(arr) { return arr.reduce((a, b) => a + b, 0); }
function printerGrp(p) { const s = String(p || '').toLowerCase(); return s.includes('snapmaker') ? 'Snapmaker U1' : s.includes('bambu') ? 'Bambu Lab' : '其他'; }
function sizeBkt(mb) { return mb < 5 ? '<5MB' : mb < 20 ? '5-20MB' : mb < 50 ? '20-50MB' : '>=50MB'; }
function cleanName(id, f) {
  const c = INIT.catalog[id] || {};
  if (c.name) {
    return c.case_id ? `${id} · ${c.name} (${c.case_id})` : `${id} · ${c.name}`;
  }
  const stem = String(f || '').replace(/\\.[^.]+$/, '').replace(/[+_]+/g, ' ').trim();
  return `${id} · ${stem.length > 32 ? stem.slice(0, 31) + '…' : stem}`;
}
function sceneSub(id, ref) {
  const c = INIT.catalog[id] || {};
  const mb = Number(c.size_mb || ref.model_mb || 0);
  const tris = Number(ref.triangles || c.triangles || 0), objs = Number(ref.objects || c.objects || 1), plates = Number(ref.plates || c.plates || 1);
  const pr = String(c.printer || ref.printer || '');
  const fmt = String(ref.format || c.format || '').toUpperCase();
  const ps = [];
  if (fmt === 'STEP') ps.push('STEP 装配体');
  else if (fmt === 'STL' && id.startsWith('P_')) ps.push('STL 基本体');
  else if (fmt === 'STL') ps.push('STL 模型');
  else ps.push(mb < 5 ? '小文件' : mb < 20 ? '中小模型' : mb < 50 ? '中大模型' : '超大模型');
  if (tris >= 10000) ps.push(`${(tris / 10000).toFixed(1)}万面`);
  else if (tris > 0) ps.push(`${tris.toLocaleString('en-US')}面`);
  if (plates > 1) ps.push(`${plates}盘`);
  if (objs > 1) ps.push(`${objs}件`);
  if (pr && !pr.toLowerCase().includes('snapmaker')) ps.push(`${pr.replace('Bambu Lab ', 'Bambu ')}→U1`);
  return ps.join(' · ');
}
function fmtSecShort(v) {
  const n = Number(v || 0);
  return n < 10 ? n.toFixed(2) : n.toFixed(1);
}
function fmtV(v, dec, u) {
  const s = dec === 0 ? Math.round(v).toLocaleString('en-US') : Number(v).toFixed(dec);
  return u ? `${s} ${u}` : s;
}
function fmtD(v, dec, u) {
  const sign = v > 0 ? '+' : v < 0 ? '-' : '';
  const s = dec === 0 ? Math.round(Math.abs(v)).toLocaleString('en-US') : Math.abs(v).toFixed(dec);
  return u ? `${sign}${s} ${u}` : `${sign}${s}`;
}
function getSlot(b, g, sl) {
  return ((b && b.scenarios && b.scenarios[g] && b.scenarios[g][sl]) || { status: 'pending' });
}
function chkChipHtml(attrName, val, label, checked, colorDot) {
  const dot = colorDot ? `<i class="chk-dot" style="background:${colorDot}"></i>` : '';
  return `<label class="chk-chip ${checked ? '' : 'off'}"><input type="checkbox" ${attrName}="${esc(val)}" ${checked ? 'checked' : ''}>${dot}<span>${esc(label)}</span></label>`;
}
function deltaBarHtml(p, maxAbs = 30, alignRight = false, lowerBetter = true) {
  const val = Number(p || 0);
  const isGood = lowerBetter ? (val < 0) : (val > 0);
  const mag = Math.abs(val);
  const w = mag < 0.05 ? 0 : Math.max(3, Math.min(50, (mag / Math.max(10, maxAbs)) * 50));
  return `<div class="dbar ${alignRight ? 'dbar-r' : ''}"><span class="dbar-mid"></span>${w > 0 ? `<span class="dbar-fill ${isGood ? 'dbar-good' : 'dbar-bad'}" style="width:${w.toFixed(1)}%"></span>` : ''}</div>`;
}

// ---------------------------------------------------------------------------
// View 1: Pairwise A/B Comparison

function computeComparison() {
  const bA = BUILDS[idA], bB = BUILDS[idB];
  const mapA = new Map((bA.models || []).map(r => [r.id, r]));
  const mapB = new Map((bB.models || []).map(r => [r.id, r]));
  const shared = (bA.models || []).filter(r => mapB.has(r.id)).map(r => r.id);
  const pairs = shared.map(id => {
    const ra = mapA.get(id), rb = mapB.get(id), ref = rb.ok ? rb : ra;
    const ga = Number(ra.gcode_gen_s || 0), gb = Number(rb.gcode_gen_s || 0);
    const ma = Number(ra.gcode_gen_priv_delta_mb || 0), mb = Number(rb.gcode_gen_priv_delta_mb || 0);
    const s2a = Number(ra.s2_load_s || 0), s2b = Number(rb.s2_load_s || 0);
    const s3a = Number(ra.s3_slice_s || 0), s3b = Number(rb.s3_slice_s || 0);
    const s4a = Number(ra.s4_export_s || 0), s4b = Number(rb.s4_export_s || 0);
    const pa = Number(ra.private_peak_mb || 0), pb = Number(rb.private_peak_mb || 0);
    const both_ok = Boolean(ra.ok && rb.ok);
    const s3p = pct(s3a, s3b), pp = pct(pa, pb);
    const regS3 = both_ok && s3p > TIME_RED_PCT && (s3b - s3a) >= MIN_ABS_S;
    const regMem = both_ok && pp > MEM_RED_PCT;
    const impS3 = both_ok && s3p < -TIME_RED_PCT && (s3a - s3b) >= MIN_ABS_S;
    return {
      id, file: ref.file, name: cleanName(id, ref.file), scene: sceneSub(id, ref),
      pg: printerGrp(ref.printer), mode: ref.config_mode || 'native',
      bkt: sizeBkt(Number(ref.model_mb || 0)),
      both_ok, ok_a: Boolean(ra.ok), ok_b: Boolean(rb.ok),
      new_fail: Boolean(ra.ok && !rb.ok), new_pass: Boolean(!ra.ok && rb.ok),
      fail_reason: rb.reason || ra.reason || rb.fail_stage || ra.fail_stage || '',
      s2_a: s2a, s2_b: s2b, s2_pct: pct(s2a, s2b),
      s3_a: s3a, s3_b: s3b, s3_pct: s3p,
      gen_a: ga, gen_b: gb, gen_pct: (ga > 0 && gb > 0) ? pct(ga, gb) : 0,
      mem_a: ma, mem_b: mb, mem_pct: (ma > 0 && mb > 0) ? pct(ma, mb) : 0,
      s4_a: s4a, s4_b: s4b, s4_pct: pct(s4a, s4b),
      priv_a: pa, priv_b: pb, priv_pct: pp,
      idle_a: Number(ra.idle_private_mb || 0), idle_b: Number(rb.idle_private_mb || 0),
      post_a: Number(ra.post_load_private_mb || 0), post_b: Number(rb.post_load_private_mb || 0),
      s2pa: Number(ra.s2_private_peak_mb || 0), s2pb: Number(rb.s2_private_peak_mb || 0),
      s3pa: Number(ra.s3_private_peak_mb || 0), s3pb: Number(rb.s3_private_peak_mb || 0),
      s4pa: Number(ra.s4_private_peak_mb || 0), s4pb: Number(rb.s4_private_peak_mb || 0),
      gmb_b: Number(rb.gcode_mb || 0), segs_b: Number(rb.motion_segments || 0),
      regS3, regMem, impS3,
    };
  });
  const okPairs = pairs.filter(p => p.both_ok);
  const genPairs = okPairs.filter(p => p.gen_a > 0 && p.gen_b > 0);
  const hasGen = genPairs.length >= Math.max(1, Math.floor(okPairs.length * 0.8));
  const okA = (bA.models || []).filter(r => r.ok).length, totA = (bA.models || []).length;
  const okB = (bB.models || []).filter(r => r.ok).length, totB = (bB.models || []).length;
  const newFails = pairs.filter(p => p.new_fail).length;
  const regS3List = okPairs.filter(p => p.regS3);
  const impS3List = okPairs.filter(p => p.impS3);
  const s3MedA = med(okPairs.map(x => x.s3_a)), s3MedB = med(okPairs.map(x => x.s3_b));
  const s3SumA = sum(okPairs.map(x => x.s3_a)), s3SumB = sum(okPairs.map(x => x.s3_b));
  const privMedA = med(okPairs.map(x => x.priv_a)), privMedB = med(okPairs.map(x => x.priv_b));
  const s3AggFail = pct(s3MedA, s3MedB) > TIME_RED_PCT || pct(pctl(okPairs.map(x => x.s3_a), 0.9), pctl(okPairs.map(x => x.s3_b), 0.9)) > TIME_RED_PCT;
  const memAggFail = pct(privMedA, privMedB) > MEM_RED_PCT;
  const isReg = newFails > 0 || s3AggFail || memAggFail;
  const fpA = bA.env && bA.env.fingerprint_id, fpB = bB.env && bB.env.fingerprint_id;
  const sameFp = Boolean(fpA && fpA === fpB);

  return { bA, bB, pairs, okPairs, genPairs, hasGen, okA, totA, okB, totB, newFails, regS3List, impS3List, s3MedA, s3MedB, s3SumA, s3SumB, privMedA, privMedB, isReg, sameFp };
}

function renderSvgGrouped(labels, va, vb, dec, showA, showB) {
  if (!showA && !showB) return '<div class="chart-empty">请至少勾选 版本 A 或 版本 B</div>';
  if (!labels.length) return '<div class="chart-empty">请至少勾选一个分组项</div>';
  const vals = [...(showA ? va : []), ...(showB ? vb : [])];
  const rawMax = vals.length ? Math.max(...vals, 1) : 1;
  let step = 1;
  for (const c of [1,2,5,10,20,50,100,200,500,1000,2000,5000]) if (rawMax / c <= 4.5) { step = c; break; }
  const yMax = step * (Math.floor(rawMax / step) + 1);
  const w = 480, h = 236, ml = 48, mr = 14, mt = 24, mb = 36, pw = w - ml - mr, ph = h - mt - mb;
  let s = `<svg viewBox="0 0 ${w} ${h}" width="100%" height="auto" xmlns="http://www.w3.org/2000/svg">`;
  for (let i = 0; i <= 4; i++) {
    const v = yMax * i / 4, y = mt + ph - ph * v / yMax;
    s += `<line x1="${ml}" y1="${y.toFixed(1)}" x2="${w-mr}" y2="${y.toFixed(1)}" stroke="#F1F5F9"/>`;
    s += `<text x="${ml-7}" y="${(y+4).toFixed(1)}" text-anchor="end" font-size="11.5" fill="#9CA3AF">${yMax >= 10 ? Math.round(v) : v.toFixed(1)}</text>`;
  }
  const n = labels.length, gw = pw / n, single = (showA ? 1 : 0) + (showB ? 1 : 0) === 1;
  const bw = single ? Math.min(26, gw * 0.42) : Math.min(18, gw * 0.30), gap = 3;
  labels.forEach((lbl, i) => {
    const cx = ml + gw * (i + 0.5);
    if (showA) {
      const a = va[i], xa = single ? (cx - bw / 2) : (cx - bw - gap / 2);
      const ha = (a / yMax) * ph, ya = mt + ph - ha, fa = dec === 0 ? Math.round(a) : a.toFixed(dec);
      s += `<rect x="${xa.toFixed(1)}" y="${ya.toFixed(1)}" width="${bw}" height="${ha.toFixed(1)}" rx="2" fill="#CBD5E1"/>`;
      s += `<text x="${(xa+bw/2).toFixed(1)}" y="${(ya-5).toFixed(1)}" text-anchor="middle" font-size="10.5" fill="#64748B">${fa}</text>`;
    }
    if (showB) {
      const b = vb[i], xb = single ? (cx - bw / 2) : (cx + gap / 2);
      const hb = (b / yMax) * ph, yb = mt + ph - hb, fb = dec === 0 ? Math.round(b) : b.toFixed(dec);
      s += `<rect x="${xb.toFixed(1)}" y="${yb.toFixed(1)}" width="${bw}" height="${hb.toFixed(1)}" rx="2" fill="#10B981"/>`;
      s += `<text x="${(xb+bw/2).toFixed(1)}" y="${(yb-5).toFixed(1)}" text-anchor="middle" font-size="10.5" font-weight="600" fill="#059669">${fb}</text>`;
    }
    s += `<text x="${cx.toFixed(1)}" y="${h-12}" text-anchor="middle" font-size="11.5" font-weight="600" fill="#374151">${esc(lbl)}</text>`;
  });
  s += `<line x1="${ml}" y1="${mt+ph}" x2="${w-mr}" y2="${mt+ph}" stroke="#E5E7EB"/></svg>`;
  return s;
}

function renderSvgHist(buckets) {
  if (!buckets.length) return '<div class="chart-empty">请至少勾选一个分布区间</div>';
  const w = 480, h = 236, ml = 40, mr = 14, mt = 24, mb = 36, pw = w - ml - mr, ph = h - mt - mb;
  const yMax = Math.max(...buckets.map(b => b[1]), 4);
  const yCeil = Math.ceil(yMax / 4) * 4 || 4;
  let s = `<svg viewBox="0 0 ${w} ${h}" width="100%" height="auto" xmlns="http://www.w3.org/2000/svg">`;
  for (let i = 0; i <= 4; i++) {
    const v = yCeil * i / 4, y = mt + ph - ph * v / yCeil;
    s += `<line x1="${ml}" y1="${y.toFixed(1)}" x2="${w-mr}" y2="${y.toFixed(1)}" stroke="#F1F5F9"/>`;
    s += `<text x="${ml-7}" y="${(y+4).toFixed(1)}" text-anchor="end" font-size="11.5" fill="#9CA3AF">${Math.round(v)}</text>`;
  }
  const gw = pw / buckets.length, bw = Math.min(36, gw * 0.55);
  buckets.forEach(([lbl, cnt, fill], i) => {
    const cx = ml + gw * (i + 0.5), x = cx - bw / 2, bh = (cnt / yCeil) * ph, y = mt + ph - bh;
    s += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw}" height="${bh.toFixed(1)}" rx="3" fill="${fill}"/>`;
    s += `<text x="${cx.toFixed(1)}" y="${(y-6).toFixed(1)}" text-anchor="middle" font-size="11.5" font-weight="600" fill="#111827">${cnt}</text>`;
    s += `<text x="${cx.toFixed(1)}" y="${h-12}" text-anchor="middle" font-size="11" fill="#4B5563">${esc(lbl)}</text>`;
  });
  s += `<line x1="${ml}" y1="${mt+ph}" x2="${w-mr}" y2="${mt+ph}" stroke="#E5E7EB"/></svg>`;
  return s;
}

function renderAB() {
  const ctx = computeComparison();
  const { bA, bB, pairs, okPairs, genPairs, hasGen, okA, totA, okB, totB, newFails, regS3List, impS3List, s3MedA, s3MedB, s3SumA, s3SumB, privMedA, privMedB, isReg, sameFp } = ctx;
  const nA = bA.display_name || bA.build_id, nB = bB.display_name || bB.build_id;

  document.querySelectorAll('#metric-tabs .tab').forEach(b => { b.disabled = METRIC_CFG[b.dataset.m].needGen && !hasGen; });
  if (METRIC_CFG[curMetric].needGen && !hasGen) curMetric = 's3';
  document.querySelectorAll('#metric-tabs .tab').forEach(b => b.classList.toggle('active', b.dataset.m === curMetric));

  const vp = document.getElementById('verdict-pill');
  vp.textContent = isReg ? 'REGRESSION' : 'PASS';
  vp.className = `pill ${isReg ? 'pill-reg' : 'pill-pass'}`;
  const fp = document.getElementById('fp-pill');
  fp.textContent = sameFp ? '同机对比' : '跨环境参考';
  fp.className = `pill pill-fp ${sameFp ? '' : 'warn'}`;
  document.getElementById('th-a').textContent = nA;
  document.getElementById('th-b').textContent = nB;

  const s1A = getSlot(bA, 'S1', 'hot'), s1B = getSlot(bB, 'S1', 'hot');
  const s1ReadyBoth = Boolean(s1A.status === 'measured' && s1B.status === 'measured' && s1A.t_ready_s && s1B.t_ready_s);
  const s1IntBoth = Boolean(s1A.status === 'measured' && s1B.status === 'measured' && s1A.interactive_s && s1B.interactive_s);
  const genSumA = sum(genPairs.map(x => x.gen_a)), genSumB = sum(genPairs.map(x => x.gen_b)), genPct = pct(genSumA, genSumB);
  const s2MedA = med(okPairs.map(x => x.s2_a)), s2MedB = med(okPairs.map(x => x.s2_b));
  const kpi3 = hasGen
    ? { k: 'G-code 生成合计', v: `${genSumA.toFixed(0)} → <span class="good">${genSumB.toFixed(0)}s</span>`, s: `${genPct.toFixed(1)}% · 省 ${(genSumA-genSumB).toFixed(0)}s`, cls: 'good' }
    : { k: 'S2 加载中位', v: `${s2MedA.toFixed(2)} → ${s2MedB.toFixed(2)}s`, s: `${pct(s2MedA, s2MedB).toFixed(1)}%`, cls: 'muted' };
  const s3MedPct = pct(s3MedA, s3MedB), s3SumPct = pct(s3SumA, s3SumB), privPct = pct(privMedA, privMedB);

  document.getElementById('kpi-strip').innerHTML = `
    <div class="kpi-item"><div class="kpi-k">通过率</div><div class="kpi-v">${okA}/${totA} → ${okB}/${totB}</div><div class="kpi-s ${newFails ? 'bad' : 'good'}">新败 ${newFails} · 加速 ${impS3List.length}</div></div>
    <div class="kpi-item"><div class="kpi-k">S3 切片中位</div><div class="kpi-v">${s3MedA.toFixed(2)} → <span class="${s3MedPct <= 0 ? 'good' : 'bad'}">${s3MedB.toFixed(2)}s</span></div><div class="kpi-s ${s3SumPct <= 0 ? 'good' : 'bad'}">中位 ${s3MedPct.toFixed(1)}% · 总 ${s3SumPct.toFixed(1)}%</div></div>
    <div class="kpi-item"><div class="kpi-k">${kpi3.k}</div><div class="kpi-v">${kpi3.v}</div><div class="kpi-s ${kpi3.cls}">${kpi3.s}</div></div>
    <div class="kpi-item"><div class="kpi-k">内存峰值中位</div><div class="kpi-v">${privMedA.toFixed(0)} → <span class="${privPct <= 0 ? 'good' : 'bad'}">${privMedB.toFixed(0)}MB</span></div><div class="kpi-s ${privPct <= 0 ? 'good' : 'bad'}">${privPct.toFixed(1)}%</div></div>`;

  // Clean 5-column Stage Table (S1 -> S6)
  const s4MedA = med(okPairs.map(x => x.s4_a)), s4MedB = med(okPairs.map(x => x.s4_b));
  const stageRows = [];
  if (s1ReadyBoth) stageRows.push(['S1 启动（日志）', `${s1A.t_ready_s.median.toFixed(2)}s`, `${s1B.t_ready_s.median.toFixed(2)}s`, pct(s1A.t_ready_s.median, s1B.t_ready_s.median), TIME_RED_PCT]);
  if (s1IntBoth) stageRows.push(['S1 启动（窗口可操作）', `${s1A.interactive_s.median.toFixed(2)}s`, `${s1B.interactive_s.median.toFixed(2)}s`, pct(s1A.interactive_s.median, s1B.interactive_s.median), TIME_RED_PCT]);
  stageRows.push(['S2 项目加载', `${s2MedA.toFixed(2)}s`, `${s2MedB.toFixed(2)}s`, pct(s2MedA, s2MedB), TIME_RED_PCT]);
  const s2StepA = getSlot(bA, 'S2', 'step_m8'), s2StepB = getSlot(bB, 'S2', 'step_m8');
  if (s2StepA.status === 'measured' && s2StepB.status === 'measured' && s2StepA.median_s != null && s2StepB.median_s != null) {
    stageRows.push(['S2 STEP 细分加载 (M8)', `${Number(s2StepA.median_s).toFixed(2)}s`, `${Number(s2StepB.median_s).toFixed(2)}s`, pct(Number(s2StepA.median_s), Number(s2StepB.median_s)), TIME_RED_PCT]);
  }
  stageRows.push(['S3 切片中位', `${s3MedA.toFixed(2)}s`, `${s3MedB.toFixed(2)}s`, s3MedPct, TIME_RED_PCT]);
  if (hasGen) stageRows.push(['G-code 生成合计', `${genSumA.toFixed(1)}s`, `${genSumB.toFixed(1)}s`, genPct, TIME_RED_PCT]);
  stageRows.push(['S4 导出 (G-code)', `${s4MedA.toFixed(2)}s`, `${s4MedB.toFixed(2)}s`, pct(s4MedA, s4MedB), TIME_RED_PCT]);
  [
    ['export_3mf_normal', 'S4 3MF 常规另存'],
    ['export_3mf_compact', 'S4 3MF 精简另存'],
    ['export_stl', 'S4 STL 模型导出'],
  ].forEach(([sl, lbl]) => {
    const xA = getSlot(bA, 'S4', sl), xB = getSlot(bB, 'S4', sl);
    if (xA.status === 'measured' && xB.status === 'measured' && xA.median_s != null && xB.median_s != null) {
      stageRows.push([lbl, `${Number(xA.median_s).toFixed(2)}s`, `${Number(xB.median_s).toFixed(2)}s`, pct(Number(xA.median_s), Number(xB.median_s)), TIME_RED_PCT]);
    }
  });
  stageRows.push(['S5 内存峰值', `${Math.round(privMedA)}MB`, `${Math.round(privMedB)}MB`, privPct, MEM_RED_PCT]);

  const s6A = getSlot(bA, 'S6', 'dialogs'), s6B = getSlot(bB, 'S6', 'dialogs');
  const s6Both = Boolean(s6A.status === 'measured' && s6B.status === 'measured' && s6A.items && s6B.items);
  const s6Wrap = document.getElementById('s6-detail-wrap');
  if (s6Both) {
    const s6Keys = Object.keys(s6A.items).filter(k => s6B.items[k] != null && s6A.items[k] != null);
    if (s6Keys.length) {
      const mA = med(s6Keys.map(k => Number(s6A.items[k])));
      const mB = med(s6Keys.map(k => Number(s6B.items[k])));
      stageRows.push(['S6 高频对话框中位', `${Math.round(mA)}ms`, `${Math.round(mB)}ms`, pct(mA, mB), TIME_RED_PCT]);
      document.getElementById('stage-heading').textContent = '各阶段对比（S1 → S6）';
      document.getElementById('s6-th-a').textContent = nA;
      document.getElementById('s6-th-b').textContent = nB;
      const s6Deltas = s6Keys.map(k => pct(Number(s6A.items[k]), Number(s6B.items[k])));
      const s6Max = Math.max(15, ...s6Deltas.map(Math.abs));
      document.getElementById('s6-tbody').innerHTML = s6Keys.map((k, idx) => {
        const va = Number(s6A.items[k]), vb = Number(s6B.items[k]), p = s6Deltas[idx];
        const cls = (p > TIME_RED_PCT && (vb - va) >= 50) ? 'bad' : p < -2.0 ? 'good' : 'muted';
        const badge = (p > TIME_RED_PCT && (vb - va) >= 50) ? '偏慢' : p < -2.0 ? '变快' : '持平';
        return `<tr><td><strong>${esc(S6_LABELS[k] || k)}</strong></td><td>${va.toFixed(1)} ms</td><td><strong>${vb.toFixed(1)} ms</strong></td><td class="${cls}">${p >= 0 ? '+' : ''}${p.toFixed(1)}%${deltaBarHtml(p, s6Max, false)}</td><td class="${cls}">${badge}</td></tr>`;
      }).join('');
      s6Wrap.style.display = 'block';
    } else {
      document.getElementById('stage-heading').textContent = '各阶段对比（S1 → S5）';
      s6Wrap.style.display = 'none';
    }
  } else {
    document.getElementById('stage-heading').textContent = '各阶段对比（S1 → S5）';
    s6Wrap.style.display = 'none';
  }

  const stageMaxAbs = Math.max(15, ...stageRows.map(r => Math.abs(r[3])));
  document.getElementById('stage-tbody').innerHTML = stageRows.map(([st, va, vb, p, th]) => {
    const cls = p > th ? 'bad' : p < -2.0 ? 'good' : 'muted';
    const badge = p > th ? '超标' : p < -2.0 ? '优化' : '持平';
    return `<tr><td><strong>${st}</strong></td><td>${va}</td><td><strong>${vb}</strong></td><td class="${cls}">${p >= 0 ? '+' : ''}${p.toFixed(1)}%${deltaBarHtml(p, stageMaxAbs, false)}</td><td class="${cls}">${badge}</td></tr>`;
  }).join('');

  // Chart Toolbar Checkboxes (Chart visibility + A/B Series)
  document.getElementById('ab-chart-vis').innerHTML =
    `<span class="ctrl-label">图表:</span>` +
    [['c1','按大小 / 内存变化'],['c2','变化分布'],['c3','提速 Top 10'],['c4','变慢模型']]
      .map(([k, lbl]) => chkChipHtml('data-abvis', k, lbl, abChartVis[k])).join('');
  document.getElementById('ab-series-chks').innerHTML =
    chkChipHtml('data-abser', 'showA', `版本 A (${nA})`, abSeries.showA, '#CBD5E1') +
    chkChipHtml('data-abser', 'showB', `版本 B (${nB})`, abSeries.showB, '#10B981');

  // Dynamic Charts Grid
  const cfg = METRIC_CFG[curMetric];
  const activePairs = cfg.needGen ? genPairs : okPairs;
  const panels = [];

  if (abChartVis.c1) {
    let optsHtml = '', svg1 = '';
    if (curChart1 === 'bucket') {
      const bkts = ['<5MB','5-20MB','20-50MB','>=50MB'].filter(b => activePairs.some(x => x.bkt === b));
      optsHtml = bkts.map(b => chkChipHtml('data-abbkt', b, b, !abBucketOff[b])).join('');
      const selBkts = bkts.filter(b => !abBucketOff[b]);
      svg1 = renderSvgGrouped(selBkts, selBkts.map(b => med(activePairs.filter(x => x.bkt === b).map(x => x[cfg.ka]))), selBkts.map(b => med(activePairs.filter(x => x.bkt === b).map(x => x[cfg.kb]))), cfg.dec === 0 ? 0 : 1, abSeries.showA, abSeries.showB);
    } else {
      const stages = [['空载','idle_a','idle_b'],['加载后','post_a','post_b'],['S2','s2pa','s2pb'],['S3','s3pa','s3pb'],['S4','s4pa','s4pb'],['峰值','priv_a','priv_b']];
      optsHtml = stages.map(([nm]) => chkChipHtml('data-abstg', nm, nm, !abStageOff[nm])).join('');
      const selSt = stages.filter(([nm]) => !abStageOff[nm]);
      svg1 = renderSvgGrouped(selSt.map(s=>s[0]), selSt.map(([,ka]) => med(okPairs.filter(x=>x[ka]>0).map(x=>x[ka]))), selSt.map(([,,kb]) => med(okPairs.filter(x=>x[kb]>0).map(x=>x[kb]))), 0, abSeries.showA, abSeries.showB);
    }
    const modeTabs = `<div class="tabs" id="chart1-tabs">
      <button class="tab ${curChart1==='bucket'?'active':''}" data-mode="bucket">按大小</button>
      <button class="tab ${curChart1==='memstage'?'active':''}" data-mode="memstage">内存变化</button>
    </div>`;
    panels.push(`<div class="chart-box"><div class="chart-head"><span class="chart-title">${curChart1==='bucket'?`${cfg.label}（按模型大小）`:'各阶段内存变化 (MB)'}</span>${modeTabs}</div><div class="chk-row chart-opts">${optsHtml}</div>${svg1}</div>`);
  }

  if (abChartVis.c2) {
    const allBins = [
      ['≥30%', activePairs.filter(x => x[cfg.kp] <= -30).length, '#10B981'],
      ['20~30%', activePairs.filter(x => x[cfg.kp] > -30 && x[cfg.kp] <= -20).length, '#10B981'],
      ['10~20%', activePairs.filter(x => x[cfg.kp] > -20 && x[cfg.kp] <= -10).length, '#34D399'],
      ['0~10%', activePairs.filter(x => x[cfg.kp] > -10 && x[cfg.kp] < 0).length, '#6EE7B7'],
      ['慢 0~8%', activePairs.filter(x => x[cfg.kp] >= 0 && x[cfg.kp] <= cfg.thresh).length, '#94A3B8'],
      ['变慢超标', activePairs.filter(x => x[cfg.kp] > cfg.thresh).length, '#EF4444'],
    ];
    const hOpts = allBins.map(([lbl,,c]) => chkChipHtml('data-abhist', lbl, lbl, !abHistOff[lbl], c)).join('');
    const selBins = allBins.filter(([lbl]) => !abHistOff[lbl]);
    panels.push(`<div class="chart-box"><div class="chart-head"><span class="chart-title">${cfg.label}变化分布</span></div><div class="chk-row chart-opts">${hOpts}</div>${renderSvgHist(selBins)}</div>`);
  }

  if (abChartVis.c3) {
    const topGain = [...activePairs].sort((x,y) => (x[cfg.kb] - x[cfg.ka]) - (y[cfg.kb] - y[cfg.ka])).slice(0, 10);
    panels.push(`<div class="chart-box"><div class="chart-head"><span class="chart-title">提速最多 Top 10</span></div>${renderSvgGrouped(topGain.map(x=>x.id), topGain.map(x=>x[cfg.ka]), topGain.map(x=>x[cfg.kb]), cfg.dec === 0 ? 0 : 1, abSeries.showA, abSeries.showB)}</div>`);
  }

  if (abChartVis.c4) {
    const topWatch = [...activePairs].filter(x => x[cfg.kp] > 0).sort((x,y) => y[cfg.kp] - x[cfg.kp]).slice(0, 10);
    panels.push(`<div class="chart-box"><div class="chart-head"><span class="chart-title">变慢模型</span></div>${topWatch.length ? renderSvgGrouped(topWatch.map(x=>x.id), topWatch.map(x=>x[cfg.ka]), topWatch.map(x=>x[cfg.kb]), cfg.dec === 0 ? 0 : 1, abSeries.showA, abSeries.showB) : '<div class="chart-empty good">无变慢模型，全部优于版本 A</div>'}</div>`);
  }

  const gridEl = document.getElementById('charts-grid');
  gridEl.className = `charts-grid ${panels.length === 1 ? 'single-col' : ''}`;
  gridEl.innerHTML = panels.length ? panels.join('') : '<div class="chart-box"><div class="chart-empty">已隐藏所有图表，可在上方重新勾选展示</div></div>';

  // Hero Model Before/After list
  const hasBasicCore = activePairs.some(x => BASIC_CORE.has(x.id));
  const typBtn = document.getElementById('btn-typ7');
  if (typBtn) typBtn.textContent = hasBasicCore ? '核心矩阵 (M1–M8)' : '7 典型样本';
  let hList = [...activePairs];
  if (curView === 'gain') hList = hList.sort((x,y) => (x[cfg.kb] - x[cfg.ka]) - (y[cfg.kb] - y[cfg.ka])).slice(0, 10);
  else if (curView === 'slow') hList = hList.sort((x,y) => y[cfg.ka] - x[cfg.ka]).slice(0, 10);
  else if (curView === 'reg') hList = hList.filter(x => x[cfg.kp] > 0).sort((x,y) => y[cfg.kp] - x[cfg.kp]).slice(0, 10);
  else if (curView === 'typ7') hList = hList.filter(x => hasBasicCore ? BASIC_CORE.has(x.id) : TYPICAL7.has(x.id));

  const maxH = Math.max(...hList.flatMap(r => [r[cfg.ka], r[cfg.kb]]), 1);
  const listMaxAbs = Math.max(20, ...hList.map(r => Math.abs(r[cfg.kp])));
  const hHtml = hList.length ? hList.map(r => {
    const va = r[cfg.ka], vb = r[cfg.kb], p = r[cfg.kp], diff = vb - va;
    const wa = (Math.max(0, va) / maxH * 100).toFixed(1), wb = (Math.max(0, vb) / maxH * 100).toFixed(1);
    const bad = p > cfg.thresh && (cfg.unit !== 's' || (vb - va) >= MIN_ABS_S);
    const pctCls = bad ? 'bad' : p < 0 ? '' : 'warn';
    return `<div class="row" onclick="this.classList.toggle('open')">
      <div><div class="m-name">${esc(r.name)}</div><div class="m-scene">${esc(r.scene)}</div></div>
      <div class="col-bars">
        <div class="bar-line"><span class="tag-old">A</span><div class="track"><div class="fill-old" style="width:${wa}%"></div></div><span class="val-old">${fmtV(va, cfg.dec, cfg.unit)}</span></div>
        <div class="bar-line"><span class="tag-new">B</span><div class="track"><div class="fill-new ${bad ? 'reg' : ''}" style="width:${wb}%"></div></div><span class="val-new">${fmtV(vb, cfg.dec, cfg.unit)}</span></div>
      </div>
      <div class="col-delta"><div class="delta-pct ${pctCls}">${p >= 0 ? '+' : ''}${p.toFixed(1)}%</div><div class="delta-abs">${fmtD(diff, cfg.dec, cfg.unit)}</div>${deltaBarHtml(p, listMaxAbs, true)}</div>
      <div class="drawer">
        <span><strong>S2:</strong> ${r.s2_a.toFixed(2)}→${r.s2_b.toFixed(2)}s</span>
        <span><strong>S3:</strong> ${r.s3_a.toFixed(2)}→${r.s3_b.toFixed(2)}s</span>
        <span><strong>G-code:</strong> ${r.gmb_b.toFixed(1)}MB / ${r.segs_b.toLocaleString()}段</span>
        <span><strong>内存:</strong> ${r.priv_a.toFixed(0)}→${r.priv_b.toFixed(0)}MB</span>
      </div>
    </div>`;
  }).join('') : `<div class="note" style="padding:18px 4px;">当前筛选下无数据。</div>`;

  const heroTotA = cfg.ka === 'priv_a' ? med(activePairs.map(x=>x.priv_a)) : sum(activePairs.map(x=>x[cfg.ka]));
  const heroTotB = cfg.kb === 'priv_b' ? med(activePairs.map(x=>x.priv_b)) : sum(activePairs.map(x=>x[cfg.kb]));
  const totPct = pct(heroTotA, heroTotB);
  const totLabel = cfg.ka === 'priv_a' ? `全量 ${activePairs.length} 项中位` : `全量 ${activePairs.length} 项合计`;
  document.getElementById('compare-list').innerHTML = hHtml + `
    <div class="row row-total">
      <div><div class="m-name">${totLabel}</div><div class="m-scene">${cfg.label}</div></div>
      <div class="col-bars"><div class="tot-compare">${fmtV(heroTotA, cfg.dec, cfg.unit)} → <strong>${fmtV(heroTotB, cfg.dec, cfg.unit)}</strong></div></div>
      <div class="col-delta"><div class="delta-pct ${totPct <= 0 ? '' : 'warn'}">${totPct >= 0 ? '+' : ''}${totPct.toFixed(1)}%</div><div class="delta-abs">${fmtD(heroTotB - heroTotA, cfg.dec, cfg.unit)}</div>${deltaBarHtml(totPct, listMaxAbs, true)}</div>
    </div>`;

  // Collapsible 8-col detail table
  const q = curQuery.trim().toLowerCase();
  const filtered = pairs.filter(r => {
    if (curFilter === 'Snapmaker U1' && r.pg !== 'Snapmaker U1') return false;
    if (curFilter === 'Bambu Lab' && r.pg !== 'Bambu Lab') return false;
    if (curFilter === 'imp' && !r.impS3 && !(hasGen && r.both_ok && r.gen_pct < -TIME_RED_PCT)) return false;
    if (curFilter === 'reg' && !(r.regS3 || r.regMem)) return false;
    if (curFilter === 'fail' && r.both_ok) return false;
    if (q && !(`${r.id} ${r.file} ${r.scene}`.toLowerCase().includes(q))) return false;
    return true;
  }).sort((x, y) => {
    const va = x[sortKey], vb = y[sortKey];
    const cmp = (typeof va === 'number' && typeof vb === 'number') ? va - vb : String(va).localeCompare(String(vb));
    return sortAsc ? cmp : -cmp;
  });

  document.getElementById('full-tbl-summary').textContent = `展开全部样本明细（共 ${pairs.length} 项 · 当前筛选 ${filtered.length} 项 · 支持导出 CSV）`;
  document.getElementById('full-tbody').innerHTML = filtered.map(r => {
    if (!r.both_ok) {
      return `<tr><td><strong>${esc(r.id)}</strong></td><td colspan="7" class="bad">A:${r.ok_a?'PASS':'FAIL'} / B:${r.ok_b?'PASS':'FAIL'}</td></tr>`;
    }
    return `<tr>
      <td title="${esc(r.file)}"><strong>${esc(r.name)}</strong></td>
      <td>${fmtSecShort(r.s2_a)}→${fmtSecShort(r.s2_b)}s</td>
      <td>${fmtSecShort(r.s3_a)}→<strong>${fmtSecShort(r.s3_b)}s</strong></td>
      <td class="${r.regS3 ? 'bad' : r.s3_pct < -2 ? 'good' : 'muted'}">${r.s3_pct.toFixed(1)}%${deltaBarHtml(r.s3_pct, 35, false)}</td>
      <td>${hasGen && r.gen_a ? `${fmtSecShort(r.gen_a)}→<strong>${fmtSecShort(r.gen_b)}s</strong>` : '—'}</td>
      <td class="${r.gen_pct < -2 ? 'good' : 'muted'}">${hasGen && r.gen_a ? `${r.gen_pct.toFixed(1)}%${deltaBarHtml(r.gen_pct, 40, false)}` : '—'}</td>
      <td>${Math.round(r.priv_a)}→${Math.round(r.priv_b)}MB</td>
      <td class="${r.regMem ? 'bad' : r.priv_pct < -2 ? 'good' : 'muted'}">${r.priv_pct.toFixed(1)}%${deltaBarHtml(r.priv_pct, 20, false)}</td>
    </tr>`;
  }).join('');
}

// ---------------------------------------------------------------------------
// View 2: Multi-Version Evolution

function commonPassedIds(builds) {
  if (!builds.length) return new Set();
  let common = null;
  builds.forEach(b => {
    const okIds = new Set((b.models || []).filter(r => r.ok).map(r => r.id));
    common = common === null ? okIds : new Set([...common].filter(id => okIds.has(id)));
  });
  return common || new Set();
}

function buildMetricsForEvo(b, scopeIds) {
  const rows = (b.models || []).filter(r => r.ok && (!scopeIds || scopeIds.has(r.id)));
  const s1 = getSlot(b, 'S1', 'hot');
  const genSlot = getSlot(b, 'S3', 'gcode_gen');
  const genRows = rows.filter(r => Number(r.gcode_gen_s || 0) > 0);
  const hasGen = genSlot.status === 'measured' && genRows.length > 0;
  const s2v = rows.map(r => Number(r.s2_load_s || 0)).filter(v => v > 0);
  const s3v = rows.map(r => Number(r.s3_slice_s || 0)).filter(v => v > 0);
  const s4v = rows.map(r => Number(r.s4_export_s || 0)).filter(v => v > 0);
  const pv = rows.map(r => Number(r.private_peak_mb || 0)).filter(v => v > 0);
  return {
    total: (b.models || []).length,
    pass_ok: (b.models || []).filter(r => r.ok).length,
    s1_ready: (s1.status === 'measured' && s1.t_ready_s && s1.t_ready_s.median != null) ? Number(s1.t_ready_s.median) : null,
    s1_int: (s1.status === 'measured' && s1.interactive_s && s1.interactive_s.median != null) ? Number(s1.interactive_s.median) : null,
    s2_med: s2v.length ? med(s2v) : null,
    s3_med: s3v.length ? med(s3v) : null,
    s3_p90: s3v.length ? pctl(s3v, 0.9) : null,
    gen_sum: hasGen ? sum(genRows.map(r => Number(r.gcode_gen_s))) : null,
    gen_med: hasGen ? med(genRows.map(r => Number(r.gcode_gen_s))) : null,
    s4_med: s4v.length ? med(s4v) : null,
    priv_med: pv.length ? med(pv) : null,
    priv_p90: pv.length ? pctl(pv, 0.9) : null,
  };
}

function renderSvgMultiLine(opts) {
  const builds = opts.builds, anchor = opts.anchor, series = opts.series, dualY = Boolean(opts.dualY);
  if (!builds.length) return '<div class="chart-empty">请至少勾选一个版本</div>';
  if (!series.length) return '<div class="chart-empty">请至少勾选一个图表选项</div>';

  const anchorFp = (anchor && anchor.env && anchor.env.fingerprint_id) || '';
  const leftVals = [], rightVals = [];
  series.forEach(sr => {
    sr.values.forEach(v => {
      if (v != null && Number.isFinite(v)) {
        if (sr.axis === 'right' && dualY) rightVals.push(v); else leftVals.push(v);
      }
    });
  });

  function bounds(vals, fixed) {
    if (fixed) return fixed;
    if (!vals.length) return [0, 10];
    let mn = Math.min(...vals), mx = Math.max(...vals);
    if (mn === mx) { mn *= 0.85; mx = mx * 1.15 || 10; }
    const sp = mx - mn;
    return [Math.max(0, mn - sp * 0.18), mx + sp * 0.18];
  }
  const [y0L, y1L] = bounds(leftVals, opts.leftBounds);
  const [y0R, y1R] = dualY ? bounds(rightVals, opts.rightBounds) : [0, 1];
  const W = 980, H = 306, ML = 58, MR = dualY ? 60 : 28, MT = 28, MB = builds.length > 7 ? 56 : 44;
  const PW = W - ML - MR, PH = H - MT - MB;
  const yPosL = v => MT + PH - ((v - y0L) / (y1L - y0L || 1)) * PH;
  const yPosR = v => MT + PH - ((v - y0R) / (y1R - y0R || 1)) * PH;
  const n = builds.length;
  const xAt = i => n === 1 ? (ML + PW / 2) : (ML + (PW * i) / (n - 1));

  let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="auto" xmlns="http://www.w3.org/2000/svg">`;
  for (let i = 0; i <= 4; i++) {
    const t = i / 4, y = MT + PH - PH * t, vL = y0L + (y1L - y0L) * t;
    svg += `<line x1="${ML}" y1="${y.toFixed(1)}" x2="${W - MR}" y2="${y.toFixed(1)}" stroke="#F1F5F9"/>`;
    svg += `<text x="${ML - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="11.5" fill="#9CA3AF">${opts.fmtAxis ? opts.fmtAxis(vL) : (y1L >= 100 ? Math.round(vL) : vL.toFixed(1))}</text>`;
    if (dualY && rightVals.length) {
      const vR = y0R + (y1R - y0R) * t;
      svg += `<text x="${W - MR + 8}" y="${(y + 4).toFixed(1)}" text-anchor="start" font-size="11.5" fill="#059669">${opts.fmtRight ? opts.fmtRight(vR) : vR.toFixed(2)}</text>`;
    }
  }

  (opts.refLines || []).forEach(rf => {
    const y = yPosL(rf.y);
    if (y >= MT - 2 && y <= MT + PH + 2) {
      svg += `<line x1="${ML}" y1="${y.toFixed(1)}" x2="${W - MR}" y2="${y.toFixed(1)}" stroke="${rf.color}" stroke-dasharray="${rf.dash || '4,3'}" stroke-width="1.3"/>`;
      svg += `<text x="${W - MR - 2}" y="${(y - 5).toFixed(1)}" text-anchor="end" font-size="11" fill="${rf.color}">${esc(rf.label)}</text>`;
    }
  });

  builds.forEach((b, i) => {
    const x = xAt(i);
    const diffFp = anchorFp && b.env && b.env.fingerprint_id && b.env.fingerprint_id !== anchorFp;
    svg += `<line x1="${x.toFixed(1)}" y1="${MT}" x2="${x.toFixed(1)}" y2="${MT + PH}" stroke="#F8FAFC"/>`;
    const lbl = `${b.display_name || b.build_id}${diffFp ? ' ⚠' : ''}`;
    const rot = n > 7 ? ` transform="rotate(-16 ${x.toFixed(1)} ${H - 18})"` : '';
    svg += `<text x="${x.toFixed(1)}" y="${H - 14}" text-anchor="middle" font-size="12" font-weight="${b.build_id === anchorId ? '700' : '600'}" fill="${diffFp ? '#B45309' : '#374151'}"${rot}>${esc(lbl)}</text>`;
  });
  svg += `<line x1="${ML}" y1="${MT + PH}" x2="${W - MR}" y2="${MT + PH}" stroke="#E5E7EB"/>`;

  const hitPoints = [];
  series.forEach((sr, sIdx) => {
    const yFn = (sr.axis === 'right' && dualY) ? yPosR : yPosL;
    let segs = [], cur = [];
    sr.values.forEach((v, i) => {
      if (v != null && Number.isFinite(v)) cur.push(`${xAt(i).toFixed(1)},${yFn(v).toFixed(1)}`);
      else if (cur.length) { segs.push(cur); cur = []; }
    });
    if (cur.length) segs.push(cur);
    segs.forEach(pts => {
      if (pts.length >= 2) svg += `<polyline fill="none" stroke="${sr.color}" stroke-width="${sr.width || 2.5}" ${sr.dash ? `stroke-dasharray="${sr.dash}"` : ''} points="${pts.join(' ')}"/>`;
    });

    const ancVal = (opts.anchorIdx != null && opts.anchorIdx >= 0) ? sr.values[opts.anchorIdx] : null;
    sr.values.forEach((v, i) => {
      const x = xAt(i), b = builds[i];
      if (v == null || !Number.isFinite(v)) {
        svg += `<circle cx="${x.toFixed(1)}" cy="${MT + PH - 8}" r="4" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.6"/>`;
        return;
      }
      const y = yFn(v);
      svg += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.8" fill="#FFFFFF" stroke="${sr.color}" stroke-width="2.5"/>`;
      const dy = (sIdx % 2 === 0) ? -10 : 17;
      svg += `<text x="${x.toFixed(1)}" y="${(y + dy).toFixed(1)}" text-anchor="middle" font-size="11.5" font-weight="600" fill="${sr.color}">${sr.fmtVal ? sr.fmtVal(v) : v.toFixed(1)}</text>`;

      let prevV = null;
      for (let k = i - 1; k >= 0; k--) { if (sr.values[k] != null) { prevV = sr.values[k]; break; } }
      const dPrev = prevV != null ? `${pct(prevV, v) >= 0 ? '+' : ''}${pct(prevV, v).toFixed(1)}%` : '—';
      const dAnc = (ancVal != null && i !== opts.anchorIdx) ? `${pct(ancVal, v) >= 0 ? '+' : ''}${pct(ancVal, v).toFixed(1)}%` : (i === opts.anchorIdx ? '基准' : '—');
      hitPoints.push({
        x, y, build: b.display_name || b.build_id, ts: String(b.order_ts || '').replace('T', ' '),
        series: sr.name, valText: `${sr.fmtVal ? sr.fmtVal(v) : v.toFixed(2)} ${sr.unit || ''}`.trim(), dPrev, dAnc,
      });
    });
  });

  hitPoints.forEach(hp => {
    svg += `<circle class="evo-hit" cx="${hp.x.toFixed(1)}" cy="${hp.y.toFixed(1)}" r="11" fill="transparent" style="cursor:pointer"`
      + ` data-build="${esc(hp.build)}" data-ts="${esc(hp.ts)}" data-series="${esc(hp.series)}"`
      + ` data-val="${esc(hp.valText)}" data-prev="${esc(hp.dPrev)}" data-anc="${esc(hp.dAnc)}"/>`;
  });
  svg += `</svg>`;
  return svg;
}

function renderEvolution() {
  const allBuilds = ORDER.map(id => BUILDS[id]).filter(Boolean);
  const ancSel = document.getElementById('evo-anchor');
  ancSel.innerHTML = ORDER.map(id => `<option value="${esc(id)}">${esc(BUILDS[id].display_name || id)}</option>`).join('');
  if (!BUILDS[anchorId]) anchorId = ORDER[0] || '';
  ancSel.value = anchorId;

  // Version filter checkboxes
  document.getElementById('evo-ver-chks').innerHTML =
    `<span class="ctrl-label">显示版本:</span>` +
    allBuilds.map(b => chkChipHtml('data-evobld', b.build_id, b.display_name || b.build_id, !evoBuildOff[b.build_id])).join('');

  const builds = allBuilds.filter(b => !evoBuildOff[b.build_id]);
  const anchor = BUILDS[anchorId];
  const anchorIdx = builds.findIndex(b => b.build_id === anchorId);
  const commonIds = commonPassedIds(builds.length ? builds : allBuilds);
  document.getElementById('evo-fair-n').textContent = `(${commonIds.size})`;
  const scopeIds = evoFair ? commonIds : null;

  const modSel = document.getElementById('evo-model-sel');
  const sharedArr = [...commonIds].sort();
  if (!sharedArr.includes(curEvoModel) && sharedArr.length) {
    curEvoModel = sharedArr.includes('M4') ? 'M4' : (sharedArr.includes('GC002') ? 'GC002' : sharedArr[0]);
  }
  modSel.innerHTML = sharedArr.map(id => {
    const r = (allBuilds[allBuilds.length - 1].models || []).find(x => x.id === id) || {};
    return `<option value="${esc(id)}">${esc(id)} · ${esc(String(r.file || '').slice(0, 18))}</option>`;
  }).join('');
  modSel.value = curEvoModel;
  modSel.style.display = curEvo === 'model' ? 'inline-block' : 'none';

  const stats = builds.map(b => buildMetricsForEvo(b, scopeIds));
  const ancSt = buildMetricsForEvo(anchor || allBuilds[0], scopeIds);
  const offMap = evoSeriesOff[curEvo] || (evoSeriesOff[curEvo] = {});

  let title = '', rawSeries = [], dualY = false, fixedLeft = null, fmtAxis = null, fmtRight = null, refLines = [];

  if (curEvo === 'index') {
    const useS1Ready = ancSt.s1_ready != null;
    const norm = (val, base) => (val != null && base) ? (val / base * 100.0) : null;
    const s1Base = useS1Ready ? ancSt.s1_ready : ancSt.s1_int;
    title = `总览变化（${anchor ? anchor.display_name : '基准'} = 100%）`;
    rawSeries = [
      { id: 's1', name: 'S1 启动', unit: '%', color: '#8B5CF6', values: stats.map(st => norm(useS1Ready ? st.s1_ready : st.s1_int, s1Base)), fmtVal: v => `${v.toFixed(1)}%` },
      { id: 's2', name: 'S2 加载', unit: '%', color: '#0EA5E9', values: stats.map(st => norm(st.s2_med, ancSt.s2_med)), fmtVal: v => `${v.toFixed(1)}%` },
      { id: 's3', name: 'S3 切片', unit: '%', color: '#2563EB', width: 2.8, values: stats.map(st => norm(st.s3_med, ancSt.s3_med)), fmtVal: v => `${v.toFixed(1)}%` },
      { id: 's4', name: 'S4 导出', unit: '%', color: '#10B981', values: stats.map(st => norm(st.s4_med, ancSt.s4_med)), fmtVal: v => `${v.toFixed(1)}%` },
      { id: 's5', name: 'S5 内存', unit: '%', color: '#F59E0B', values: stats.map(st => norm(st.priv_med, ancSt.priv_med)), fmtVal: v => `${v.toFixed(1)}%` },
    ];
    // Optional reference-lines checkbox
    const activeSeries = rawSeries.filter(s => !offMap[s.id]);
    const nums = activeSeries.flatMap(s => s.values.filter(v => v != null));
    const mn = nums.length ? Math.min(80, ...nums, 95) - 5 : 80;
    const mx = nums.length ? Math.max(offMap['ref'] ? 102 : 112, ...nums) + 5 : 115;
    fixedLeft = [Math.floor(mn / 5) * 5, Math.ceil(mx / 5) * 5];
    fmtAxis = v => `${Math.round(v)}%`;
    if (!offMap['ref']) {
      refLines = [
        { y: 100, color: '#94A3B8', dash: '3,3', label: '基准 100%' },
        { y: 100 + TIME_RED_PCT, color: '#EF4444', dash: '5,4', label: `耗时 +${TIME_RED_PCT}%` },
        { y: 100 + MEM_RED_PCT, color: '#F59E0B', dash: '2,3', label: `内存 +${MEM_RED_PCT}%` },
      ];
    }
  } else if (curEvo === 's3') {
    title = 'S3 切片耗时趋势 (s)';
    fmtAxis = v => `${v.toFixed(0)}s`;
    rawSeries = [
      { id: 'med', name: 'S3 中位', unit: 's', color: '#2563EB', width: 2.8, values: stats.map(st => st.s3_med), fmtVal: v => v.toFixed(2) },
      { id: 'p90', name: 'S3 P90', unit: 's', color: '#64748B', dash: '5,4', values: stats.map(st => st.s3_p90), fmtVal: v => v.toFixed(2) },
    ];
  } else if (curEvo === 'gen') {
    title = 'G-code 生成耗时趋势 (s)';
    dualY = true; fmtAxis = v => `${v.toFixed(0)}s`; fmtRight = v => `${v.toFixed(2)}s`;
    rawSeries = [
      { id: 'sum', name: '生成总耗时', unit: 's', color: '#10B981', width: 2.8, values: stats.map(st => st.gen_sum), fmtVal: v => v.toFixed(1) },
      { id: 'med', name: '单模型中位', unit: 's', axis: 'right', color: '#2563EB', dash: '4,3', values: stats.map(st => st.gen_med), fmtVal: v => v.toFixed(2) },
    ];
  } else if (curEvo === 's1') {
    title = 'S1 启动耗时趋势 (s)';
    fmtAxis = v => `${v.toFixed(1)}s`;
    rawSeries = [
      { id: 'ready', name: '日志就绪', unit: 's', color: '#2563EB', width: 2.8, values: stats.map(st => st.s1_ready), fmtVal: v => v.toFixed(2) },
      { id: 'w32', name: '窗口可操作', unit: 's', color: '#94A3B8', dash: '5,4', values: stats.map(st => st.s1_int), fmtVal: v => v.toFixed(2) },
    ];
  } else if (curEvo === 's2s4') {
    title = 'S2 加载与 S4 导出趋势 (s)';
    dualY = true; fmtAxis = v => `${v.toFixed(1)}s`; fmtRight = v => `${v.toFixed(2)}s`;
    rawSeries = [
      { id: 's2', name: 'S2 加载', unit: 's', color: '#0EA5E9', width: 2.6, values: stats.map(st => st.s2_med), fmtVal: v => v.toFixed(2) },
      { id: 's4', name: 'S4 导出', unit: 's', axis: 'right', color: '#10B981', width: 2.6, values: stats.map(st => st.s4_med), fmtVal: v => v.toFixed(2) },
    ];
  } else if (curEvo === 'priv') {
    title = '内存峰值趋势 (MB)';
    fmtAxis = v => `${Math.round(v)}`;
    rawSeries = [
      { id: 'med', name: '峰值中位', unit: 'MB', color: '#F59E0B', width: 2.8, values: stats.map(st => st.priv_med), fmtVal: v => Math.round(v) },
      { id: 'p90', name: 'P90', unit: 'MB', color: '#64748B', dash: '5,4', values: stats.map(st => st.priv_p90), fmtVal: v => Math.round(v) },
    ];
  } else if (curEvo === 'model') {
    const mRows = builds.map(b => (b.models || []).find(r => r.id === curEvoModel) || null);
    const refR = mRows.find(Boolean) || {};
    title = `单模型追踪：${cleanName(curEvoModel, refR.file || '')}`;
    dualY = true; fmtAxis = v => `${v.toFixed(1)}s`; fmtRight = v => `${Math.round(v)}MB`;
    rawSeries = [
      { id: 's3', name: 'S3 切片', unit: 's', color: '#2563EB', width: 2.8, values: mRows.map(r => r && r.ok ? Number(r.s3_slice_s) : null), fmtVal: v => v.toFixed(2) },
      { id: 's2', name: 'S2 加载', unit: 's', color: '#0EA5E9', values: mRows.map(r => r && r.ok ? Number(r.s2_load_s) : null), fmtVal: v => v.toFixed(2) },
      { id: 'gen', name: 'G-code 生成', unit: 's', color: '#10B981', values: mRows.map(r => r && r.ok && Number(r.gcode_gen_s || 0) > 0 ? Number(r.gcode_gen_s) : null), fmtVal: v => v.toFixed(2) },
      { id: 'priv', name: '内存峰值', unit: 'MB', axis: 'right', color: '#F59E0B', dash: '4,3', values: mRows.map(r => r && r.ok ? Number(r.private_peak_mb) : null), fmtVal: v => Math.round(v) },
    ];
  }

  let seriesChksHtml = rawSeries.map(sr => chkChipHtml('data-evoser', sr.id, sr.name, !offMap[sr.id], sr.color)).join('');
  if (curEvo === 'index') {
    seriesChksHtml += chkChipHtml('data-evoser', 'ref', '红线参考', !offMap['ref'], '#EF4444');
  }
  document.getElementById('evo-chart-title').textContent = title;
  document.getElementById('evo-series-chks').innerHTML = seriesChksHtml;

  const activeSeries = rawSeries.filter(sr => !offMap[sr.id]);
  document.getElementById('evo-chart').innerHTML = renderSvgMultiLine({
    builds, anchor, anchorIdx, series: activeSeries, dualY,
    leftBounds: fixedLeft, fmtAxis, fmtRight, refLines,
  });

  const tip = document.getElementById('svg-tip');
  document.querySelectorAll('#evo-chart .evo-hit').forEach(el => {
    el.addEventListener('mouseenter', () => {
      const d = el.dataset;
      tip.innerHTML = `<strong>${esc(d.build)}</strong> · ${esc(d.ts)}<br>${esc(d.series)}: <strong>${esc(d.val)}</strong><br>较前版 ${esc(d.prev)} · 较基准 ${esc(d.anc)}`;
      tip.style.display = 'block';
    });
    el.addEventListener('mousemove', e => {
      tip.style.left = `${Math.min(window.innerWidth - 290, e.clientX + 14)}px`;
      tip.style.top = `${Math.max(12, e.clientY - 12)}px`;
    });
    el.addEventListener('mouseleave', () => { tip.style.display = 'none'; });
  });

  // Clean 9-col table (one value per cell)
  document.getElementById('evo-tbody').innerHTML = allBuilds.map(b => {
    const st = buildMetricsForEvo(b, scopeIds), bid = b.build_id;
    const isAnc = bid === anchorId;
    const s1Txt = st.s1_ready != null ? `${st.s1_ready.toFixed(2)}s` : (st.s1_int != null ? `${st.s1_int.toFixed(2)}s` : '<span class="muted">—</span>');
    return `<tr>
      <td><strong>${esc(b.display_name || bid)}</strong>${isAnc ? '<span class="tag-badge anchor">基准</span>' : ''}</td>
      <td>${st.pass_ok}/${st.total}</td>
      <td>${s1Txt}</td>
      <td>${st.s2_med != null ? `${st.s2_med.toFixed(2)}s` : '—'}</td>
      <td><strong>${st.s3_med != null ? st.s3_med.toFixed(2) + 's' : '—'}</strong></td>
      <td>${st.gen_sum != null ? `<strong>${st.gen_sum.toFixed(1)}s</strong>` : '<span class="badge-pending">未采</span>'}</td>
      <td>${st.s4_med != null ? `${st.s4_med.toFixed(2)}s` : '—'}</td>
      <td>${st.priv_med != null ? `${Math.round(st.priv_med)}MB` : '—'}</td>
      <td>
        <button class="btn btn-xs" onclick="setBuildAB('A','${esc(bid)}')">设为 A</button>
        <button class="btn btn-xs" onclick="setBuildAB('B','${esc(bid)}')">设为 B</button>
      </td>
    </tr>`;
  }).join('');
}

// ---------------------------------------------------------------------------
// View 3: S1-S7 Coverage Matrix

function slotValueSummary(spec, slotObj) {
  if (!slotObj || slotObj.status !== 'measured') return null;
  if (spec.key === 'S1.hot') {
    if (slotObj.t_ready_s && slotObj.t_ready_s.median != null) return `${slotObj.t_ready_s.median.toFixed(2)}s`;
    if (slotObj.interactive_s && slotObj.interactive_s.median != null) return `${slotObj.interactive_s.median.toFixed(2)}s`;
    return '已测';
  }
  if (spec.key === 'S3.gcode_gen') return slotObj.sum_s != null ? `${slotObj.sum_s.toFixed(1)}s` : '已测';
  if (spec.key === 'S5.chain_mem') return slotObj.private_peak_med_mb != null ? `${Math.round(slotObj.private_peak_med_mb)}MB` : '已测';
  if (spec.key === 'S2.step_m8') {
    const s = slotObj.median_s != null ? `${Number(slotObj.median_s).toFixed(2)}s` : '已测';
    return slotObj.step_dialog_ms != null ? `${s} (框 ${Math.round(slotObj.step_dialog_ms)}ms)` : s;
  }
  if (spec.key === 'S6.dialogs') {
    const cnt = slotObj.items ? Object.keys(slotObj.items).length : 0;
    if (slotObj.median_ms != null) return `中位 ${Math.round(Number(slotObj.median_ms))}ms${cnt ? ` (${cnt}项)` : ''}`;
    if (slotObj.items) {
      const vals = Object.values(slotObj.items).map(Number).filter(v => Number.isFinite(v));
      if (vals.length) return `中位 ${Math.round(med(vals))}ms (${vals.length}项)`;
    }
  }
  if (spec.group === 'S4' && spec.slot !== 'gcode' && slotObj.median_s != null) {
    const base = `${Number(slotObj.median_s).toFixed(2)}s`;
    if (slotObj.throughput_mb_s != null) return `${base} · ${Number(slotObj.throughput_mb_s).toFixed(2)}MB/s`;
    if (slotObj.size_mb != null) return `${base} (${Number(slotObj.size_mb).toFixed(2)}MB)`;
    return base;
  }
  if (slotObj.median_s != null) return `${Number(slotObj.median_s).toFixed(2)}s`;
  if (slotObj.duration_s != null) return `${Number(slotObj.duration_s).toFixed(1)}s`;
  if (slotObj.private_steady_mb != null) return `${Math.round(slotObj.private_steady_mb)}MB`;
  if (slotObj.private_peak_mb != null) return `${Math.round(slotObj.private_peak_mb)}MB`;
  if (slotObj.rotate_fps != null) return `${slotObj.rotate_fps}fps`;
  return '已测';
}

function renderCoverage() {
  const builds = ORDER.map(id => BUILDS[id]).filter(Boolean);
  const catalog = INIT.slot_catalog || [];

  document.getElementById('cov-strip').innerHTML = builds.map(b => {
    const cov = b.coverage || { measured_count: 0, total_slots: catalog.length };
    const pCov = cov.total_slots ? (cov.measured_count / cov.total_slots * 100) : 0;
    return `<div class="cov-card">
      <div><strong>${esc(b.display_name || b.build_id)}</strong></div>
      <div class="muted">${cov.measured_count} / ${cov.total_slots} 已测</div>
      <div class="cov-bar"><div class="cov-fill" style="width:${pCov.toFixed(1)}%"></div></div>
    </div>`;
  }).join('');

  document.getElementById('cov-thead').innerHTML = `<tr><th>编号</th><th>测试项</th><th>阶段</th>${builds.map(b => `<th>${esc(b.display_name || b.build_id)}</th>`).join('')}</tr>`;

  const rows = catalog.filter(spec => {
    const sts = builds.map(b => getSlot(b, spec.group, spec.slot).status === 'measured');
    if (curCovFilter === 'measured') return sts.some(Boolean);
    if (curCovFilter === 'pending') return sts.some(s => !s);
    if (curCovFilter === 'P0' || curCovFilter === 'P1' || curCovFilter === 'P2') return spec.phase === curCovFilter;
    return true;
  });

  document.getElementById('cov-tbody').innerHTML = rows.map(spec => {
    const cells = builds.map(b => {
      const sl = getSlot(b, spec.group, spec.slot);
      const txt = slotValueSummary(spec, sl);
      return txt ? `<td><span class="badge-ok">✓ ${esc(txt)}</span></td>` : `<td><span class="badge-pending">待测</span></td>`;
    }).join('');
    return `<tr><td><code>${esc(spec.key)}</code></td><td>${esc(spec.label)}</td><td class="muted">${esc(spec.phase)}</td>${cells}</tr>`;
  }).join('');

  const bA = BUILDS[idA] || builds[0] || {}, bB = BUILDS[idB] || builds[builds.length - 1] || {};
  const eA = bA.env || {}, eB = bB.env || {}, binA = bA.binary || {}, binB = bB.binary || {};
  document.getElementById('meta-note').innerHTML =
    `<strong>A (${esc(bA.display_name || bA.build_id)}):</strong> ${esc(eA.hostname)} | exe <code>${esc(binA.exe_sha256_16)}</code> ${binA.dll_sha256_16 ? `| dll <code>${esc(binA.dll_sha256_16)}</code>` : ''}<br>` +
    `<strong>B (${esc(bB.display_name || bB.build_id)}):</strong> ${esc(eB.hostname)} | exe <code>${esc(binB.exe_sha256_16)}</code> ${binB.dll_sha256_16 ? `| dll <code>${esc(binB.dll_sha256_16)}</code>` : ''}<br>` +
    `<strong>判定标准：</strong>单模型耗时 &gt;+${TIME_RED_PCT}% 且 ≥${MIN_ABS_S}s，或内存 &gt;+${MEM_RED_PCT}% 判红。`;
}

function switchView(v) {
  activeView = v;
  document.querySelectorAll('#main-tabs .seg-tab').forEach(b => b.classList.toggle('active', b.dataset.view === v));
  document.querySelectorAll('.view-panel').forEach(p => p.classList.toggle('active', p.id === `view-${v}`));
}

window.setBuildAB = function(side, bid) {
  if (!BUILDS[bid]) return;
  if (side === 'A') idA = bid; else idB = bid;
  syncSelectors();
  switchView('ab');
  renderAll();
};

function renderAll() {
  renderAB();
  renderEvolution();
  renderCoverage();
}

function syncSelectors() {
  const sa = document.getElementById('sel-a'), sb = document.getElementById('sel-b');
  sa.innerHTML = ORDER.map(id => `<option value="${esc(id)}">${esc(BUILDS[id].display_name || id)} (${(BUILDS[id].models || []).length})</option>`).join('');
  sb.innerHTML = sa.innerHTML;
  sa.value = idA; sb.value = idB;
}

// ---------------------------------------------------------------------------
// JSON Import / Normalization

function normalizeLegacyBuild(d, fileName) {
  const meta = d.meta || {};
  const exeStr = String(meta.exe || fileName || '');
  const parts = exeStr.replace(/\\\\/g, '/').split('/').filter(Boolean);
  let bid = String(fileName || 'imported').replace(/\\.json$/i, '');
  if (parts.length >= 3 && parts[parts.length - 1].toLowerCase().endsWith('.exe')) bid = parts[parts.length - 3];

  const sc = {};
  (INIT.slot_catalog || []).forEach(sp => {
    sc[sp.group] = sc[sp.group] || {};
    sc[sp.group][sp.slot] = { status: 'pending', updated_at: null };
  });
  const s1 = d.s1_hot_startup || {};
  if (s1.valid_n) sc.S1.hot = { status: 'measured', updated_at: meta.generated || null, ...s1 };
  const okRows = (d.rows || []).filter(r => r.ok);
  if (okRows.length) {
    const s2 = okRows.map(r => Number(r.s2_load_s || 0)).filter(v => v > 0);
    const s3 = okRows.map(r => Number(r.s3_slice_s || 0)).filter(v => v > 0);
    const s4 = okRows.map(r => Number(r.s4_export_s || 0)).filter(v => v > 0);
    const pv = okRows.map(r => Number(r.private_peak_mb || 0)).filter(v => v > 0);
    if (s2.length) sc.S2.project_hot = { status: 'measured', median_s: med(s2), p90_s: pctl(s2, 0.9), sum_s: sum(s2) };
    if (s3.length) sc.S3.slice_single = { status: 'measured', median_s: med(s3), p90_s: pctl(s3, 0.9), sum_s: sum(s3) };
    const genRows = okRows.filter(r => Number(r.gcode_gen_s || 0) > 0);
    if (genRows.length) sc.S3.gcode_gen = { status: 'measured', median_s: med(genRows.map(r => Number(r.gcode_gen_s))), sum_s: sum(genRows.map(r => Number(r.gcode_gen_s))) };
    if (s4.length) sc.S4.gcode = { status: 'measured', median_s: med(s4), p90_s: pctl(s4, 0.9), sum_s: sum(s4) };
    if (pv.length) sc.S5.chain_mem = { status: 'measured', private_peak_med_mb: med(pv), private_peak_p90_mb: pctl(pv, 0.9), private_peak_max_mb: Math.max(...pv) };
  }
  const measured = [];
  (INIT.slot_catalog || []).forEach(sp => {
    if (sc[sp.group][sp.slot].status === 'measured') measured.push(sp.key);
  });
  const mtime = String(meta.exe_mtime || meta.generated || '').trim().replace(' ', 'T');
  return {
    schema_version: '2.0',
    build_id: bid, display_name: bid,
    order_ts: mtime || new Date().toISOString().slice(0, 19),
    collected_at: String(meta.generated || ''), tags: ['imported'], notes: '',
    env: { hostname: meta.hostname || '', cpu: meta.cpu || '', ram_gb: meta.ram_gb || 0, fingerprint_id: meta.fingerprint_id || '' },
    binary: { exe: meta.exe || '', exe_mtime: meta.exe_mtime || '', exe_sha256_16: meta.exe_sha256_16 || '', dll_sha256_16: meta.dll_sha256_16 || '' },
    coverage: { measured_slots: measured, total_slots: (INIT.slot_catalog || []).length, measured_count: measured.length },
    scenarios: sc, models: d.rows,
  };
}

function normalizeImportedJson(d, fileName) {
  if (d && Array.isArray(d.builds)) return d.builds;
  if (d && d.schema_version === '2.0' && d.scenarios && d.build_id) return [d];
  if (d && Array.isArray(d.rows)) return [normalizeLegacyBuild(d, fileName)];
  throw new Error('不支持的 JSON 格式（需 schema v2.0 perf_history / build 或旧版 gui_*.json）');
}

function upsertBuild(b) {
  const id = b.build_id || b.id;
  if (!id) throw new Error('缺少 build_id');
  BUILDS[id] = b;
  if (!ORDER.includes(id)) ORDER.push(id);
  delete evoBuildOff[id];
  sortOrder();
  idB = id;
}

function importJsonFiles(files) {
  Array.from(files).forEach(file => {
    const reader = new FileReader();
    reader.onload = e => {
      try {
        const d = JSON.parse(e.target.result);
        normalizeImportedJson(d, file.name).forEach(upsertBuild);
        syncSelectors();
        renderAll();
      } catch (err) {
        alert(`导入 ${file.name} 失败: ${err.message}`);
      }
    };
    reader.readAsText(file, 'utf-8');
  });
}

initFromPayload();

// Top-level View Tab switching
document.querySelectorAll('#main-tabs .seg-tab').forEach(b => b.addEventListener('click', () => switchView(b.dataset.view)));

// Import / Export / Drag-drop
document.getElementById('btn-import').addEventListener('click', () => document.getElementById('file-input').click());
document.getElementById('file-input').addEventListener('change', e => importJsonFiles(e.target.files));
document.getElementById('btn-export-hist').addEventListener('click', () => {
  const out = {
    schema_version: '2.0',
    updated_at: new Date().toISOString().slice(0, 19).replace('T', ' '),
    anchor_build_id: anchorId,
    default_compare: [idA, idB],
    thresholds: INIT.thresholds,
    slot_catalog: INIT.slot_catalog,
    builds: ORDER.map(id => BUILDS[id]),
  };
  const blob = new Blob([JSON.stringify(out, null, 2)], { type: 'application/json;charset=utf-8;' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'perf_history.json';
  a.click();
});
document.body.addEventListener('dragover', e => { e.preventDefault(); document.body.classList.add('drag-over'); });
document.body.addEventListener('dragleave', e => { if (e.target === document.body) document.body.classList.remove('drag-over'); });
document.body.addEventListener('drop', e => { e.preventDefault(); document.body.classList.remove('drag-over'); if (e.dataTransfer.files.length) importJsonFiles(e.dataTransfer.files); });

// A/B selectors & tabs
document.getElementById('sel-a').addEventListener('change', e => { idA = e.target.value; renderAB(); renderCoverage(); });
document.getElementById('sel-b').addEventListener('change', e => { idB = e.target.value; renderAB(); renderCoverage(); });
document.getElementById('btn-swap').addEventListener('click', () => { [idA, idB] = [idB, idA]; syncSelectors(); renderAB(); renderCoverage(); });

document.querySelectorAll('#metric-tabs .tab').forEach(b => b.addEventListener('click', () => {
  if (b.disabled) return;
  document.querySelectorAll('#metric-tabs .tab').forEach(x => x.classList.remove('active'));
  b.classList.add('active'); curMetric = b.dataset.m; renderAB();
}));
document.querySelectorAll('#view-tabs .tab').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('#view-tabs .tab').forEach(x => x.classList.remove('active'));
  b.classList.add('active'); curView = b.dataset.v; renderAB();
}));
document.querySelectorAll('#filter-tabs .tab').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('#filter-tabs .tab').forEach(x => x.classList.remove('active'));
  b.classList.add('active'); curFilter = b.dataset.f; renderAB();
}));
document.getElementById('search-box').addEventListener('input', e => { curQuery = e.target.value; renderAB(); });
document.querySelectorAll('th.sort').forEach(th => th.addEventListener('click', () => {
  const k = th.dataset.sk;
  sortAsc = (sortKey === k) ? !sortAsc : true;
  sortKey = k; renderAB();
}));
document.getElementById('btn-csv').addEventListener('click', () => {
  const { pairs, bA, bB } = computeComparison();
  const hdr = ['ID','文件名','双方通过','S2_A','S2_B','S3_A','S3_B','S3_Delta%','GcodeGen_A','GcodeGen_B','GcodeGen_Delta%','PrivPeak_A','PrivPeak_B','Priv_Delta%'];
  const lines = [hdr.join(',')].concat(pairs.map(r => [
    r.id, `"${String(r.file).replace(/"/g,'""')}"`, r.both_ok,
    r.s2_a, r.s2_b, r.s3_a, r.s3_b, r.s3_pct, r.gen_a, r.gen_b, r.gen_pct, r.priv_a, r.priv_b, r.priv_pct
  ].join(',')));
  const blob = new Blob(['\\uFEFF' + lines.join('\\n')], { type: 'text/csv;charset=utf-8;' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `AB_${bA.build_id}_vs_${bB.build_id}.csv`;
  a.click();
});

// Event delegation for A/B chart checkboxes & chart1 mode tabs
document.getElementById('ab-chart-toolbar').addEventListener('change', e => {
  const t = e.target;
  if (!t || !t.dataset) return;
  if (t.dataset.abvis) { abChartVis[t.dataset.abvis] = t.checked; renderAB(); }
  else if (t.dataset.abser) { abSeries[t.dataset.abser] = t.checked; renderAB(); }
});
document.getElementById('charts-grid').addEventListener('click', e => {
  const btn = e.target && e.target.dataset && e.target.dataset.mode ? e.target : null;
  if (btn) { curChart1 = btn.dataset.mode; renderAB(); }
});
document.getElementById('charts-grid').addEventListener('change', e => {
  const t = e.target;
  if (!t || !t.dataset) return;
  if (t.dataset.abbkt) { abBucketOff[t.dataset.abbkt] = !t.checked; renderAB(); }
  else if (t.dataset.abstg) { abStageOff[t.dataset.abstg] = !t.checked; renderAB(); }
  else if (t.dataset.abhist) { abHistOff[t.dataset.abhist] = !t.checked; renderAB(); }
});

// Evolution tabs, selects & checkbox delegation
document.querySelectorAll('#evo-tabs .tab').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('#evo-tabs .tab').forEach(x => x.classList.remove('active'));
  b.classList.add('active'); curEvo = b.dataset.em; renderEvolution();
}));
document.getElementById('evo-anchor').addEventListener('change', e => { anchorId = e.target.value; renderEvolution(); });
document.getElementById('evo-model-sel').addEventListener('change', e => { curEvoModel = e.target.value; renderEvolution(); });
document.getElementById('evo-fair').addEventListener('change', e => { evoFair = Boolean(e.target.checked); renderEvolution(); });
document.getElementById('evo-ver-chks').addEventListener('change', e => {
  const t = e.target;
  if (t && t.dataset && t.dataset.evobld) { evoBuildOff[t.dataset.evobld] = !t.checked; renderEvolution(); }
});
document.getElementById('evo-series-chks').addEventListener('change', e => {
  const t = e.target;
  if (t && t.dataset && t.dataset.evoser) {
    const m = evoSeriesOff[curEvo] || (evoSeriesOff[curEvo] = {});
    m[t.dataset.evoser] = !t.checked;
    renderEvolution();
  }
});

// Coverage tabs
document.querySelectorAll('#cov-tabs .tab').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('#cov-tabs .tab').forEach(x => x.classList.remove('active'));
  b.classList.add('active'); curCovFilter = b.dataset.cf; renderCoverage();
}));

function applyHistoryPayload(d, sourceLabel) {
  const builds = normalizeImportedJson(d, sourceLabel || 'perf_history.json');
  Object.keys(BUILDS).forEach(k => delete BUILDS[k]);
  ORDER = [];
  builds.forEach(b => {
    const id = b.build_id || b.id;
    if (!id) return;
    BUILDS[id] = b;
    if (!ORDER.includes(id)) ORDER.push(id);
  });
  sortOrder();
  const dc = (d && Array.isArray(d.default_compare)) ? d.default_compare : [];
  idA = (dc[0] && BUILDS[dc[0]]) ? dc[0] : (ORDER[Math.max(0, ORDER.length - 2)] || ORDER[0] || '');
  idB = (dc[1] && BUILDS[dc[1]]) ? dc[1] : (ORDER[ORDER.length - 1] || '');
  anchorId = (d && d.anchor_build_id && BUILDS[d.anchor_build_id]) ? d.anchor_build_id : (ORDER[0] || '');
  if (d && Array.isArray(d.slot_catalog) && d.slot_catalog.length) INIT.slot_catalog = d.slot_catalog;
  if (d && d.thresholds) INIT.thresholds = d.thresholds;
  const sampleCount = Math.max(...ORDER.map(id => (BUILDS[id].models || []).length), 0);
  curView = (sampleCount > 0 && sampleCount <= 20) ? 'all' : 'gain';
  document.querySelectorAll('#view-tabs .tab').forEach(x => x.classList.toggle('active', x.dataset.v === curView));
  syncSelectors();
  renderAll();
  const ft = document.getElementById('page-footer');
  if (ft && sourceLabel) ft.textContent = `实时数据源：${sourceLabel} · 静态展示模式`;
}

async function loadRemoteHistory(url) {
  if (!url || typeof fetch !== 'function') return false;
  try {
    const resp = await fetch(url, { cache: 'no-cache' });
    if (!resp.ok) return false;
    const data = await resp.json();
    applyHistoryPayload(data, url);
    return true;
  } catch (_err) {
    return false;
  }
}

syncSelectors();
renderAll();

// Static-server mode: auto-fetch external JSON over http(s) and wire dataset switcher
(function initStaticServerMode() {
  const dsSel = document.getElementById('sel-dataset');
  const datasets = Array.isArray(INIT.datasets) ? INIT.datasets : [];
  const isHttp = typeof window !== 'undefined' && window.location && /^https?:$/i.test(String(window.location.protocol || ''));
  let queryData = '';
  try {
    if (typeof window !== 'undefined' && window.location && window.location.search && typeof URLSearchParams === 'function') {
      queryData = new URLSearchParams(window.location.search).get('data') || '';
    }
  } catch (_e) {}

  if (dsSel && datasets.length > 1) {
    dsSel.innerHTML = datasets.map(d => `<option value="${esc(d.url)}">${esc(d.label)}</option>`).join('');
    dsSel.value = queryData || INIT.data_url || datasets[0].url;
    dsSel.style.display = 'inline-block';
    dsSel.addEventListener('change', e => { loadRemoteHistory(e.target.value); });
  }
  const targetUrl = queryData || (isHttp ? (INIT.data_url || '') : '');
  if (isHttp && targetUrl) loadRemoteHistory(targetUrl);
})();
</script>
</body>
</html>
"""


def build_dashboard(
    history_path: Path = DEFAULT_HISTORY,
    out_path: Path = DEFAULT_OUT,
    catalog_path: Path = DEFAULT_CATALOG,
    samples_yaml_path: Path = DEFAULT_SAMPLES_YAML,
    title: str = "Snapmaker Orca 性能看板",
    brand: str = "Orca 性能看板",
    data_url: str = "",
    datasets: list[dict[str, str]] | None = None,
) -> Path:
    history = json.loads(history_path.read_text(encoding="utf-8"))
    builds = [_compact_build(b) for b in (history.get("builds") or [])]
    if not builds:
        raise ValueError(f"No builds found in {history_path}")

    cat_map: dict[str, dict[str, Any]] = {}
    actual_cat = catalog_path if catalog_path.is_file() else FALLBACK_CATALOG
    if actual_cat.is_file():
        for item in json.loads(actual_cat.read_text(encoding="utf-8")).get("cases", []):
            cat_map[item["id"]] = {
                "triangles": item.get("triangles", 0),
                "objects": item.get("objects", 1),
                "plates": item.get("plates", 1),
                "size_mb": item.get("size_mb", 0.0),
                "printer": item.get("printer", ""),
            }

    if samples_yaml_path.is_file():
        samples_cfg = (yaml.safe_load(samples_yaml_path.read_text(encoding="utf-8")) or {}).get("samples") or {}
        for sid, smeta in samples_cfg.items():
            cid = smeta.get("case_id") or ""
            base = dict(cat_map.get(cid, {})) if cid else {}
            fmt = (smeta.get("formats") or ["3MF"])[0]
            cat_map[sid] = {
                "name": smeta.get("name") or sid,
                "spec": smeta.get("spec") or "",
                "format": fmt,
                "case_id": cid,
                "triangles": int(smeta.get("faces") or base.get("triangles") or 0),
                "objects": int(smeta.get("expected_objects") or base.get("objects") or (11 if sid == "M8" else 1)),
                "plates": int(base.get("plates") or 1),
                "size_mb": float(base.get("size_mb") or 0.0),
                "printer": base.get("printer") or ("Snapmaker U1" if fmt != "3MF" else ""),
            }

    payload = {
        "schema_version": history.get("schema_version", "2.0"),
        "anchor_build_id": history.get("anchor_build_id") or builds[0]["build_id"],
        "default_compare": history.get("default_compare") or [],
        "thresholds": history.get("thresholds") or {},
        "slot_catalog": history.get("slot_catalog") or [],
        "builds": builds,
        "catalog": cat_map,
        "data_url": data_url,
        "datasets": datasets or [],
    }
    payload_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html_doc = (
        HTML_TEMPLATE
        .replace("__PAYLOAD_JSON__", payload_json)
        .replace("__NOW_STR__", time.strftime("%Y-%m-%d %H:%M:%S"))
        .replace("__PAGE_TITLE__", title)
        .replace("__BRAND_TITLE__", brand)
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_doc, encoding="utf-8")
    return out_path


def _sync_store_dir(src_dir: Path, dst_dir: Path) -> bool:
    if not (src_dir / "perf_history.json").is_file():
        return False
    dst_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("schema.json", "perf_history.json"):
        sp = src_dir / fname
        if sp.is_file():
            shutil.copy2(sp, dst_dir / fname)
    src_builds = src_dir / "builds"
    if src_builds.is_dir():
        dst_builds = dst_dir / "builds"
        if dst_builds.exists():
            shutil.rmtree(dst_builds)
        dst_builds.mkdir(parents=True, exist_ok=True)
        for bp in sorted(src_builds.glob("*.json")):
            shutil.copy2(bp, dst_builds / bp.name)
    return True


def export_web_site(
    web_dir: Path,
    basic_store_dir: Path = FORK_ROOT / "data" / "perf_store_basic",
    full_store_dir: Path = FORK_ROOT / "data" / "perf_store",
    catalog_path: Path = DEFAULT_CATALOG,
    samples_yaml_path: Path = DEFAULT_SAMPLES_YAML,
) -> Path:
    """Export a self-contained static web root (`index.html` + `data/perf_store*/`)."""
    web_dir = Path(web_dir)
    web_dir.mkdir(parents=True, exist_ok=True)
    data_root = web_dir / "data"

    datasets: list[dict[str, str]] = []
    default_hist: Path | None = None
    default_url = ""

    if _sync_store_dir(basic_store_dir, data_root / "perf_store_basic"):
        u = "./data/perf_store_basic/perf_history.json"
        datasets.append({"id": "basic", "label": "基本模型 (13)", "url": u})
        default_hist = data_root / "perf_store_basic" / "perf_history.json"
        default_url = u

    if _sync_store_dir(full_store_dir, data_root / "perf_store"):
        u = "./data/perf_store/perf_history.json"
        datasets.append({"id": "full", "label": "全量模型 (100)", "url": u})
        if default_hist is None:
            default_hist = data_root / "perf_store" / "perf_history.json"
            default_url = u

    if default_hist is None:
        raise FileNotFoundError(f"No perf_history.json found in {basic_store_dir} or {full_store_dir}")

    return build_dashboard(
        history_path=default_hist,
        out_path=web_dir / "index.html",
        catalog_path=catalog_path,
        samples_yaml_path=samples_yaml_path,
        title="Snapmaker Orca 性能看板",
        brand="Orca 性能看板",
        data_url=default_url,
        datasets=datasets,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build Snapmaker Orca Performance Dashboard HTML")
    ap.add_argument("--history", type=Path, default=DEFAULT_HISTORY)
    ap.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    ap.add_argument("--samples-yaml", type=Path, default=DEFAULT_SAMPLES_YAML)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--title", default="Snapmaker Orca 性能看板")
    ap.add_argument("--brand", default="Orca 性能看板")
    ap.add_argument("--data-url", default="", help="Relative/HTTP JSON URL to auto-fetch when served over http(s)")
    ap.add_argument("--export-web", type=Path, default=None, help="Export static web server root (index.html + data/)")
    args = ap.parse_args(argv)
    if args.export_web:
        out = export_web_site(
            args.export_web,
            catalog_path=args.catalog,
            samples_yaml_path=args.samples_yaml,
        )
        print(f"Exported Static Web Site: {args.export_web} (entry: {out}, {out.stat().st_size} bytes)")
        return 0
    out = build_dashboard(
        args.history,
        args.out,
        args.catalog,
        samples_yaml_path=args.samples_yaml,
        title=args.title,
        brand=args.brand,
        data_url=args.data_url,
    )
    print(f"Generated Dashboard: {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
