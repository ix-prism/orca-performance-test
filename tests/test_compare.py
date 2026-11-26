# -*- coding: utf-8 -*-
"""三层基线判定与门控链路测试。"""
from __future__ import annotations

import json
from pathlib import Path

from orca_perf.report.compare import compare, group_key, save_baseline


TH = {"time": {"yellow_pct": 5, "red_pct": 10, "p90_retest_pct": 15},
      "memory": {"yellow_pct": 3, "red_pct": 5},
      "cpu_gpu": {"observe_from_pct": 5, "red_pct": 20},
      "fps": {"observe_from_pct": 5, "red_pct": 20},
      "cv_retest": 0.10}


def _rows(base_ms, cand_ms=None, scenario="S3", sample="M2", cache="hot"):
    def row(vals):
        return {"scenario": scenario, "sample": sample, "cache": cache,
                "n": len(vals), "median_ms": sorted(vals)[len(vals)//2],
                "p90_ms": max(vals), "cv_pct": 1.0, "raw_ms": vals,
                "run_ids": [], "failures": [], "events_complete": True,
                "natural_spread_pct": 2.0}
    base = [row(base_ms)] if base_ms else []
    cand = [row(cand_ms)] if cand_ms else []
    return base, cand


def test_save_and_compare_pass(tmp_path: Path):
    base_rows, _ = _rows([1000] * 5)
    p = save_baseline(base_rows, tmp_path / "v1.json", tier="v1")
    doc = json.loads(p.read_text(encoding="utf-8"))
    assert group_key(base_rows[0]) in doc["groups"]
    _, cand_rows = _rows(None, [1010] * 5)
    verdicts = compare(cand_rows, doc, TH)
    assert verdicts[0]["level"] == "PASS"
    assert abs(verdicts[0]["delta_pct"] - 1.0) < 0.1


def test_compare_regression(tmp_path: Path):
    base_rows, _ = _rows([1000] * 5)
    doc = json.loads(save_baseline(base_rows, tmp_path / "v1.json", tier="v1")
                     .read_text(encoding="utf-8"))
    _, cand_rows = _rows(None, [1150] * 5)          # +15% → 红线
    verdicts = compare(cand_rows, doc, TH)
    assert verdicts[0]["level"] == "REGRESSION"


def test_compare_observe_zone(tmp_path: Path):
    base_rows, _ = _rows([1000] * 5)
    doc = json.loads(save_baseline(base_rows, tmp_path / "v1.json", tier="v1")
                     .read_text(encoding="utf-8"))
    _, cand_rows = _rows(None, [1070] * 5)          # +7% → 黄线观察区
    verdicts = compare(cand_rows, doc, TH)
    assert verdicts[0]["level"] == "OBSERVE"


def test_compare_missing_candidate_listed(tmp_path: Path):
    base_rows, _ = _rows([1000] * 5)
    doc = json.loads(save_baseline(base_rows, tmp_path / "v1.json", tier="v1")
                     .read_text(encoding="utf-8"))
    verdicts = compare([], doc, TH)
    assert verdicts[0]["level"] == "NO_CANDIDATE"
