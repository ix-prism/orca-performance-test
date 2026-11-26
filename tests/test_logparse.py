# -*- coding: utf-8 -*-
"""日志解析单元测试 —— 按真实日志格式（%APPDATA%/Snapmaker_Orca/log/ 实测样例）。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from orca_perf.parser.logparse import (
    extract_version,
    find_log_for_launch,
    parse_line,
    stage_diff,
)

SAMPLE_LINES = [
    "[warning]\t2026-11-19 18:07:13.684550[Thread 0x0000c57c]:========================================",
    "[warning]\t2026-11-19 18:07:13.686552[Thread 0x0000c57c]:Snapmaker Orca Version Information",
    "[warning]\t2026-11-19 18:07:13.686552[Thread 0x0000c57c]:[Version] Snapmaker Orca: 2.4.2, Build: 01.10.01.50",
    "[warning]\t2026-11-19 18:07:14.216170[Thread 0x0000110d8]:[FLUTTER_FLOW] [gateway] [port_ready] port=30996",
    "[info]\t2026-11-19 18:07:21.131231[Thread 0x0000c57c]:[FLUTTER_FLOW] [webview] [navigation_requested] view=home",
    "not a log line",
]


def test_parse_line_real_format():
    ln = parse_line(SAMPLE_LINES[2])
    assert ln is not None
    assert ln.level == "warning"
    assert ln.ts == datetime(2026, 11, 19, 18, 7, 13, 686552)
    assert ln.tid == "0x0000c57c"
    assert "Snapmaker Orca: 2.4.2" in ln.msg


def test_parse_line_rejects_garbage():
    assert parse_line("not a log line") is None


def test_extract_version():
    lines = [ln for ln in map(parse_line, SAMPLE_LINES) if ln]
    v = extract_version(lines)
    assert v == {"version": "2.4.2", "build": "01.10.01.50",
                 "at": "2026-11-19T18:07:13.686552"}


def test_stage_diff_ordered_with_delta():
    lines = [ln for ln in map(parse_line, SAMPLE_LINES) if ln]
    stages = stage_diff(lines)
    names = [s["stage"] for s in stages]
    assert "app_start" in names and "gateway_ready" in names
    # gateway_ready(18:07:14.216170) - app_start(18:07:13.686552) ≈ 0.529618s
    gr = next(s for s in stages if s["stage"] == "gateway_ready")
    assert abs(gr["delta_s"] - 0.529618) < 1e-3


def test_find_log_for_launch(tmp_path: Path):
    (tmp_path / "2026-11-19-18-07-13.log.0").write_text("", encoding="utf-8")
    (tmp_path / "2026-11-18-12-12-38.log.0").write_text("", encoding="utf-8")
    hit = find_log_for_launch(tmp_path, datetime(2026, 11, 19, 18, 7, 10))
    assert hit is not None and "18-07-13" in hit.name
    assert find_log_for_launch(tmp_path, datetime(2026, 11, 20, 0, 0, 0)) is None
