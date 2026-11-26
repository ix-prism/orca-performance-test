# -*- coding: utf-8 -*-
"""飞书同步字段映射单测（纯函数，不调用 lark-cli）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orca_perf.report import feishu_sync


def _run_dir(tmp_path: Path, meta: dict, result: dict) -> Path:
    d = tmp_path / "runs" / meta["run_id"]
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    (d / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return d


def test_run_fields_mapping(tmp_path):
    d = _run_dir(tmp_path, {
        "run_id": "20261126-000000-abcdef12", "scenario": "S3",
        "sample": "M2_medium", "cache_mode": "hot", "hostname": "pt_work_pc",
        "fingerprint_id": "fp123", "device_id": "pt_work_pc",
        "operator": "pt", "notes": "n", "orca_version": {"version": "v2.4.2"},
    }, {
        "duration_ms": 4123.45,
        "metrics": {"sampling": {"n": 8, "median_ms": 4100.0,
                                 "p90_ms": 4250.0, "cv_pct": 2.1}},
    })
    f = feishu_sync._run_fields(d)
    assert f["run_id"] == "20261126-000000-abcdef12"
    assert f["场景"] == "S3" and f["样本"] == "M2_medium"
    assert f["缓存模式"] == "hot" and f["通过"] is True
    assert f["耗时ms"] == pytest.approx(4123.45, abs=0.1)
    assert f["被测版本"] == "v2.4.2"
    assert f["有效采样数"] == 8 and f["中位数ms"] == 4100.0
    assert "失败原因" not in f          # 空值不写


def test_run_fields_failure(tmp_path):
    d = _run_dir(tmp_path, {
        "run_id": "r2", "scenario": "S2", "sample": None, "cache_mode": "none",
        "hostname": "h", "fingerprint_id": "fp", "device_id": "",
    }, {"duration_ms": None, "failure": "超时"})
    f = feishu_sync._run_fields(d)
    assert f["通过"] is False and f["失败原因"] == "超时"
    assert "缓存模式" not in f          # none 不是合法选项，省略
    assert "耗时ms" not in f


def test_baseline_rows_mapping(tmp_path, monkeypatch):
    runs = tmp_path / "data" / "runs" / "rid1"
    runs.mkdir(parents=True)
    (runs / "meta.json").write_text(json.dumps(
        {"device_id": "pt_work_pc", "operator": "pt"}), encoding="utf-8")
    monkeypatch.setattr(feishu_sync, "PROJECT_ROOT", tmp_path)
    base = {"tier": "v1", "created": "2026-11-25 20:41:45", "note": "试采",
            "groups": {"S2/M1/hot": {"n": 8, "median_ms": 2135.34,
                                     "p90_ms": 2400.0, "cv_pct": 1.7,
                                     "run_ids": ["rid1"]}}}
    rows = feishu_sync._baseline_rows(base)
    assert len(rows) == 1
    r = rows[0]
    assert r["基线ID"] == "v1/S2/M1"
    assert r["场景"] == "S2" and r["样本"] == "M1"
    assert r["设备"] == "pt_work_pc" and r["执行人"] == "pt"
    assert r["有效采样数"] == 8 and r["中位数ms"] == 2135.3
    assert r["执行日期"] == "2026-11-25 20:41"
