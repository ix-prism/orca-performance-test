"""基线管理：组校验、人工晋级、注册表、三层对比、指纹闸门、统计辅助（离线）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orca_perf.report import compare as bl
from orca_perf.stats.significance import mann_whitney_u, min_samples

TH = {"time": {"yellow_pct": 5, "red_pct": 10, "p90_retest_pct": 15},
      "memory": {"yellow_pct": 3, "red_pct": 5},
      "cpu_gpu": {"observe_from_pct": 5, "red_pct": 20},
      "fps": {"observe_from_pct": 5, "red_pct": 20},
      "cv_retest": 0.10}

VER = {"version": "2.4.2.0", "build_id": "aaa", "channel": "官网 release", "install_method": "portable"}


def row(vals, fp="fp1", build="aaa", scenario="S3", sample="M2", failures=(), mem=None, metric="time",
        variant="", device="pt_work_pc", ver=None):
    from orca_perf.stats.metrics import summarize
    s = summarize(vals)
    r = {"scenario": scenario, "sample": sample, "cache": "hot", "variant": variant, "metric": metric,
         "unit": "ms", "n": s.n, "median_ms": s.median, "p90_ms": s.p90, "cv_pct": round(s.cv_pct, 2),
         "min_ms": s.minimum, "max_ms": s.maximum, "raw_ms": list(vals), "run_ids": [f"r{i}" for i in range(s.n)],
         "failures": list(failures), "events_complete": True,
         "builds": {build: {**(ver or VER), "build_id": build}}, "fingerprint_ids": [fp],
         "fingerprints": {fp: {"hostname": "h"}}, "devices": [device], "operators": ["qa"], "drift": []}
    if mem:
        r["memory"] = {"metric": "private_peak_mb", "n": len(mem), "median": sorted(mem)[len(mem) // 2],
                       "cv_pct": 1.0, "raw": mem}
    return r


def test_validate_rejects_failures_cv_mixed_and_small_n():
    ok = row([1000 + i for i in range(10)])
    assert bl.validate_group(ok, "v1", 10, 10) == []
    assert any("采样" in x for x in bl.validate_group(row([1000] * 5), "v1", 10, 10))
    assert any("失败" in x for x in bl.validate_group(row([1000] * 10, failures=["x"]), "v1", 10, 10))
    assert any("CV" in x for x in bl.validate_group(row([1000, 2000, 1000, 2000, 1000]), "candidate", 5, 10))
    mixed = row([1000] * 10)
    mixed["builds"]["bbb"] = {}
    assert any("构建" in x for x in bl.validate_group(mixed, "v1", 10, 10))
    no_channel = row([1000] * 10, ver={"version": "2.4.2.0", "build_id": "aaa"})
    assert any("渠道" in x for x in bl.validate_group(no_channel, "v1", 10, 10))


def test_build_baseline_carries_identity_fields():
    doc = bl.build_baseline([row([1000 + i for i in range(10)])], "candidate", note="试")
    assert doc["schema"] == 2 and doc["device_id"] == "pt_work_pc"
    assert doc["fingerprint_id"] == "fp1" and doc["build_id"] == "aaa"
    assert doc["orca_version"]["channel"] == "官网 release"
    g = doc["groups"]["S3/M2/hot"]
    assert g["valid"] and g["n"] == 10 and g["run_ids"] and "p90_ms" in g and "cv_pct" in g


def _write(tmp: Path, doc: dict, name="cand.json") -> Path:
    p = tmp / name
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return p


def test_promote_requires_reviewer_and_freezes_v1(tmp_path, monkeypatch):
    monkeypatch.setattr("orca_perf.config.get_settings", lambda: type("S", (), {"raw": {
        "sample_sizes": {"baseline_v1": 10, "screening": 5}}})())
    doc = bl.build_baseline([row([1000 + i for i in range(10)])], "candidate")
    f = _write(tmp_path, doc)
    reg = tmp_path / "reg"
    with pytest.raises(ValueError, match="评审人"):
        bl.promote(f, reg, "v1", "")
    out, dropped = bl.promote(f, reg, "v1", "张三")
    assert out.exists() and not dropped
    assert bl.current(reg, "pt_work_pc", "v1")["reviewer"] == "张三"
    with pytest.raises(ValueError, match="已冻结"):
        bl.promote(f, reg, "v1", "张三")
    bl.promote(f, reg, "approved", "李四")
    idx = bl.load_index(reg, "pt_work_pc")
    assert idx["approved"] and len(idx["history"]) == 2


def test_promote_refuses_invalid_groups_unless_partial(tmp_path, monkeypatch):
    monkeypatch.setattr("orca_perf.config.get_settings", lambda: type("S", (), {"raw": {
        "sample_sizes": {"baseline_v1": 10, "screening": 5}}})())
    doc = bl.build_baseline([row([1000 + i for i in range(10)]),
                             row([1000] * 10, sample="M7", failures=["boom"])], "candidate")
    f = _write(tmp_path, doc)
    with pytest.raises(ValueError, match="不合格"):
        bl.promote(f, tmp_path / "reg", "approved", "张三")
    out, dropped = bl.promote(f, tmp_path / "reg", "approved", "张三", allow_partial=True)
    assert dropped == ["S3/M7/hot"]
    assert list(json.loads(out.read_text(encoding="utf-8"))["groups"]) == ["S3/M2/hot"]


def test_compare_env_changed_is_not_judged():
    base = bl.build_baseline([row([1000] * 10)], "approved")
    v = bl.compare([row([2000] * 10, fp="fp2")], base, TH)
    assert v[0]["level"] == "ENV_CHANGED"


def test_dual_compare_and_report():
    approved = bl.build_baseline([row([1000 + i for i in range(10)], mem=[500.0] * 10)], "approved")
    v1 = bl.build_baseline([row([900 + i for i in range(10)], mem=[480.0] * 10)], "v1")
    cand = [row([1080 + i for i in range(5)], mem=[530.0] * 5)]
    table = bl.dual_compare(cand, approved, v1, TH)
    r = table[0]
    assert r["approved"]["level"] == "OBSERVE"          # +8%：黄线
    assert r["v1"]["level"] == "REGRESSION"             # 相对 v1 +20%：累积劣化在锚点层显形
    assert r["approved"]["memory"]["level"] == "REGRESSION"   # 内存 +6% > 5%
    assert bl.overall_level(r) == "REGRESSION"
    md = bl.format_report(table, approved, v1, {"version": "x", "build_id": "b", "fingerprint_id": "fp1"})
    assert "vs 上一批准" in md and "红线命中：1 组" in md


def test_fps_metric_uses_frame_rate_direction():
    base = bl.build_baseline([row([8.0] * 10, scenario="S7_FPS", metric="fps", variant="rotate@presentmon")],
                             "approved")
    worse = row([10.5] * 5, scenario="S7_FPS", metric="fps", variant="rotate@presentmon")   # 帧率 -24%
    v = bl.compare([worse], base, TH)[0]
    assert v["level"] in ("RETEST", "REGRESSION")


def test_mann_whitney_exact_and_min_samples():
    r = mann_whitney_u([1, 2, 3, 4, 5], [6, 7, 8, 9, 10])
    assert r["method"] == "exact" and r["u"] == 0 and abs(r["p_two_sided"] - 0.0079) < 1e-3
    same = mann_whitney_u([1, 2, 3, 4, 5], [1, 2, 3, 4, 5])
    assert same["p_two_sided"] == 1.0
    assert min_samples(5.6, 10) == 6 and min_samples(2.1, 10) == 5 and min_samples(None, 10) is None
