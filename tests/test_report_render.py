# -*- coding: utf-8 -*-
"""单 run 报告渲染单测（不启动 Orca、不联网）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orca_perf.report import render


def _mk_run(root: Path, rid: str, meta: dict, result: dict,
            events: list[dict] | None = None) -> Path:
    d = root / rid
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    (d / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    if events:
        (d / "events.jsonl").write_text(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n",
            encoding="utf-8")
    return d


@pytest.fixture()
def runs_root(tmp_path: Path) -> Path:
    root = tmp_path / "runs"
    _mk_run(root, "ok-s4", {
        "run_id": "ok-s4", "scenario": "S4", "sample": "M2_medium",
        "cache_mode": "hot", "hostname": "pt_work_pc", "device_id": "pt_work_pc",
        "fingerprint_id": "fp1", "operator": "pt",
        "fingerprint": {"os": "Win11", "cpu": "Ryzen", "ram_total_gb": 32},
        "precheck_summary": "[PASS] 环境自检\n  √ 可用内存: 9GB",
        "cold_prep": None, "repeat_index": 0,
    }, {
        "duration_ms": 1513.48,
        "metrics": {"out_path": "D:/x/M2_medium_143309_04565c.gcode",
                    "size_mb": 10.9, "motion_segments": 389738,
                    "has_end_mark": True},
        "failure": "",
    }, [{"name": "start", "t_perf": 100.0, "detail": "export_dropdown"},
        {"name": "end", "t_perf": 101.5, "detail": "write_complete"}])
    _mk_run(root, "bad-s2", {
        "run_id": "bad-s2", "scenario": "S2", "sample": "M8_assembly",
        "cache_mode": "hot", "hostname": "pt_work_pc", "fingerprint_id": "fp1",
        "fingerprint": {}, "precheck_summary": "[PASS] 环境自检", "repeat_index": 0,
    }, {"duration_ms": None, "metrics": {}, "failure": "STEP 导入参数框未能关闭"})
    return root


def test_load_runs_order_and_fields(runs_root):
    runs = render.load_runs(runs_root, ["bad-s2", "ok-s4"])
    assert [r.run_id for r in runs] == ["bad-s2", "ok-s4"]
    assert runs[1].ok and runs[1].status == "PASS"
    assert not runs[0].ok and runs[0].status == "FAIL"
    assert len(runs[1].events) == 2


def test_render_markdown_content(runs_root):
    runs = render.load_runs(runs_root, ["ok-s4", "bad-s2"])
    md = render.render_markdown(runs, [])
    assert "ok-s4" in md and "bad-s2" in md
    assert "1513.5 ms" in md
    assert "10.9MB / 389738 运动段，结束标记 OK" in md
    assert "STEP 导入参数框未能关闭" in md
    assert "[PASS] 环境自检" in md
    assert "计时事件" in md and "export_dropdown" in md


def test_render_html_content(runs_root):
    runs = render.load_runs(runs_root, ["ok-s4", "bad-s2"])
    html = render.render_html(runs, [])
    assert html.startswith("<!DOCTYPE html>")
    assert 'class="pass"' in html and 'class="fail"' in html
    assert "ok-s4" in html and "STEP 导入参数框未能关闭" in html
    assert "<style>" in html          # 自包含样式


def test_write_report_by_suffix(runs_root, tmp_path):
    md_path = render.write_report(runs_root, ["ok-s4"], tmp_path / "r.html")
    assert md_path.suffix == ".html"
    assert "<!DOCTYPE html>" in md_path.read_text(encoding="utf-8")
    md_path = tmp_path / "r2.md"
    render.write_report(runs_root, ["ok-s4"], md_path)
    assert "# Orca 性能测试报告" in md_path.read_text(encoding="utf-8")


def test_write_report_empty_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        render.write_report(tmp_path / "empty", ["nope"])
