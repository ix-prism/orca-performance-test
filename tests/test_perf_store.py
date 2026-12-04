# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_perf_dashboard  # noqa: E402
import perf_store  # noqa: E402


def _make_legacy_json(path: Path, exe_name: str, mtime: str, include_gen: bool = True) -> Path:
    rows = [
        {
            "id": "GC001",
            "file": "a.3mf",
            "printer": "Snapmaker U1",
            "plates": 1,
            "model_mb": 2.0,
            "ok": True,
            "s2_load_s": 2.5,
            "s3_slice_s": 10.0,
            "s4_export_s": 0.4,
            "idle_private_mb": 800.0,
            "post_load_private_mb": 1200.0,
            "s2_private_peak_mb": 1400.0,
            "s3_private_peak_mb": 2200.0,
            "s4_private_peak_mb": 1800.0,
            "private_peak_mb": 2200.0,
            "ws_peak_mb": 2400.0,
            "cpu_peak_pct": 800.0,
            "gcode_mb": 5.0,
            "motion_segments": 100000,
            "export_mb_s": 12.5,
        },
        {
            "id": "GC002",
            "file": "b.3mf",
            "printer": "Snapmaker U1",
            "plates": 1,
            "model_mb": 25.0,
            "ok": True,
            "s2_load_s": 7.5,
            "s3_slice_s": 30.0,
            "s4_export_s": 0.8,
            "idle_private_mb": 900.0,
            "post_load_private_mb": 1900.0,
            "s2_private_peak_mb": 2100.0,
            "s3_private_peak_mb": 4200.0,
            "s4_private_peak_mb": 3500.0,
            "private_peak_mb": 4200.0,
            "ws_peak_mb": 4400.0,
            "cpu_peak_pct": 1200.0,
            "gcode_mb": 16.0,
            "motion_segments": 400000,
            "export_mb_s": 20.0,
        },
    ]
    if include_gen:
        rows[0]["gcode_gen_s"] = 3.0
        rows[0]["gcode_gen_priv_delta_mb"] = 100.0
        rows[1]["gcode_gen_s"] = 9.0
        rows[1]["gcode_gen_priv_delta_mb"] = 300.0

    payload = {
        "meta": {
            "generated": mtime,
            "hostname": "TEST-HOST",
            "cpu": "Ryzen Test",
            "ram_gb": 32,
            "fingerprint_id": "fp_test_1234",
            "exe": f"E:/builds/{exe_name}/Snapmaker_Orca/snapmaker-orca.exe",
            "exe_mtime": mtime,
            "exe_sha256_16": "deadbeef01234567",
        },
        "s1_hot_startup": {
            "n": 5,
            "valid_n": 5,
            "t_show_s": {"median": 15.0, "mean": 15.1, "p90": 15.5, "cv_pct": 2.0},
            "t_ready_s": {"median": 19.0, "mean": 19.1, "p90": 19.6, "cv_pct": 2.2},
            "interactive_s": {"median": 20.5, "mean": 20.6, "p90": 21.0, "cv_pct": 2.5},
            "private_peak_mb": {"median": 1500.0, "mean": 1510.0, "p90": 1550.0, "cv_pct": 1.8},
        },
        "rows": rows,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_fixed_schema_has_30_slots_and_incremental_merge(tmp_path: Path) -> None:
    store = tmp_path / "perf_store"
    store.mkdir()
    (store / "schema.json").write_text(
        json.dumps(perf_store.build_schema_doc(), ensure_ascii=False, indent=2), encoding="utf-8"
    )

    src1 = _make_legacy_json(tmp_path / "b1.json", "250-196-aaa", "2026-12-01 10:00:00", include_gen=False)
    b1 = perf_store.parse_source_to_build(src1, build_id="250-196-aaa")
    _, info1 = perf_store.add_or_merge_build(store, b1, source_label="b1.json")

    assert info1["action"] == "created"
    assert b1["coverage"]["total_slots"] == 30
    assert b1["coverage"]["measured_count"] == 5
    # Absent gcode_gen_s must remain pending, never falsified as 0
    assert b1["scenarios"]["S3"]["gcode_gen"]["status"] == "pending"
    assert perf_store.validate_store(store) == []

    # Incremental merge-slot on a pending slot succeeds without touching measured slots
    updated = perf_store.merge_slot(
        store,
        "250-196-aaa",
        "S5.idle_10min",
        {"duration_s": 600, "private_steady_mb": 612.4, "cpu_mean_pct": 0.8},
    )
    assert updated["coverage"]["measured_count"] == 6
    assert updated["scenarios"]["S5"]["idle_10min"]["status"] == "measured"
    assert updated["scenarios"]["S3"]["slice_single"]["median_s"] == 20.0

    # Refuses overwriting already-measured slot without overwrite=True
    with pytest.raises(ValueError, match="already measured"):
        perf_store.merge_slot(store, "250-196-aaa", "S5.idle_10min", {"private_steady_mb": 700.0})

    # Allows overwrite when explicitly requested
    updated2 = perf_store.merge_slot(
        store, "250-196-aaa", "S5.idle_10min", {"private_steady_mb": 620.0}, overwrite=True
    )
    assert updated2["scenarios"]["S5"]["idle_10min"]["private_steady_mb"] == 620.0

    # Rejects unknown slots to protect fixed schema
    with pytest.raises(ValueError, match="Unknown slot"):
        perf_store.merge_slot(store, "250-196-aaa", "S9.magic", {"x": 1})


def test_incremental_add_build_chronological_and_dashboard_html(tmp_path: Path) -> None:
    store = tmp_path / "perf_store"
    store.mkdir()
    (store / "schema.json").write_text(
        json.dumps(perf_store.build_schema_doc(), ensure_ascii=False, indent=2), encoding="utf-8"
    )

    s_new = _make_legacy_json(tmp_path / "new.json", "250-198-zzz", "2026-12-03 09:00:00", include_gen=True)
    s_old = _make_legacy_json(tmp_path / "old.json", "250-196-aaa", "2026-12-01 09:00:00", include_gen=True)
    perf_store.add_or_merge_build(store, perf_store.parse_source_to_build(s_new, build_id="250-198-zzz"), "new.json")
    perf_store.add_or_merge_build(store, perf_store.parse_source_to_build(s_old, build_id="250-196-aaa"), "old.json")

    assert perf_store.validate_store(store) == []
    hist = json.loads((store / "perf_history.json").read_text(encoding="utf-8"))
    assert [b["build_id"] for b in hist["builds"]] == ["250-196-aaa", "250-198-zzz"]

    out_html = tmp_path / "dash.html"
    build_perf_dashboard.build_dashboard(
        history_path=store / "perf_history.json",
        out_path=out_html,
        catalog_path=tmp_path / "missing_catalog.json",
    )
    html_text = out_html.read_text(encoding="utf-8")
    assert "250-196-aaa" in html_text
    assert "250-198-zzz" in html_text
    assert "多版本性能趋势" in html_text
    assert "__PAYLOAD_JSON__" not in html_text


def test_completed_template_fields_and_cli_run_ingestion(tmp_path: Path) -> None:
    store = tmp_path / "perf_store_basic"
    store.mkdir()
    schema_doc = perf_store.build_schema_doc()
    (store / "schema.json").write_text(json.dumps(schema_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    # Verify all 4 newly completed schema template areas exist in schema.json
    slots_by_key = {s["key"]: s["fields"] for s in schema_doc["slot_catalog"]}
    assert "profile" in slots_by_key["S1.hot"]
    for k in ("S4.export_3mf_normal", "S4.export_3mf_compact", "S4.export_stl"):
        assert "sample" in slots_by_key[k] and "throughput_mb_s" in slots_by_key[k]
    assert "gpu_util_pct" in slots_by_key["S5.compute_m7"]
    assert "vram_shared_mb" in slots_by_key["S5.compute_m7"]
    assert "median_ms" in slots_by_key["S6.dialogs"]
    for mk in ("repo_path", "format", "objects", "triangles", "step_param_dialog", "step_dialog_ms"):
        assert mk in schema_doc["model_keys"]
    assert "dataset" in schema_doc["top_level_fields"]

    # Build source with S1 profile + STEP M8 row + extras (S4 multi-format + S6 dialogs)
    src = tmp_path / "basic_run.json"
    src.write_text(
        json.dumps(
            {
                "meta": {
                    "generated": "2026-12-03 16:50:00",
                    "dataset": "basic_13_matrix",
                    "hostname": "TEST-HOST",
                    "fingerprint_id": "fp_basic",
                    "exe": "E:/builds/250-197-test/Snapmaker_Orca/snapmaker-orca.exe",
                    "exe_mtime": "2026-12-03 16:00:00",
                },
                "s1_hot_startup": {
                    "n": 2,
                    "valid_n": 2,
                    "t_ready_s": {"median": 20.0, "mean": 20.0, "p90": 20.5, "cv_pct": 1.0},
                    "runs": [
                        {"ok": True, "profile": {"GUI_App::on_init_inner": {"load_presets": 2400.0, "total_ms": 17000.0}}},
                        {"ok": True, "profile": {"GUI_App::on_init_inner": {"load_presets": 2600.0, "total_ms": 18000.0}}},
                    ],
                },
                "extras": {
                    "s4_extra": {
                        "export_3mf_normal": {"ok": True, "sample": "M1", "median_s": 0.75, "size_mb": 1.5, "throughput_mb_s": 2.0},
                    },
                    "s6_dialogs": {
                        "repeat": 2,
                        "items": {"preferences": {"median_ms": 1000.0}, "about": {"median_ms": 200.0}},
                    },
                },
                "rows": [
                    {
                        "id": "M8",
                        "file": "STEP 源文件 (M8_assembly.step)",
                        "repo_path": "generated/M8_assembly.step",
                        "format": "STEP",
                        "printer": "Snapmaker U1",
                        "plates": 1,
                        "objects": 11,
                        "triangles": 0,
                        "model_mb": 0.2,
                        "ok": True,
                        "s2_load_s": 3.2,
                        "step_param_dialog": True,
                        "step_dialog_ms": 950.0,
                        "s3_slice_s": 5.0,
                        "gcode_gen_s": 2.1,
                        "s4_export_s": 0.3,
                        "private_peak_mb": 2600.0,
                        "ws_peak_mb": 2900.0,
                        "cpu_peak_pct": 600.0,
                        "gcode_mb": 3.0,
                        "motion_segments": 50000,
                        "export_mb_s": 10.0,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    b = perf_store.parse_source_to_build(src, build_id="250-197-test")
    perf_store.add_or_merge_build(store, b, source_label="basic_run.json")
    assert b["dataset"] == "basic_13_matrix"
    assert b["scenarios"]["S1"]["hot"]["profile"]["GUI_App::on_init_inner"]["load_presets"] == 2500.0
    assert b["scenarios"]["S2"]["step_m8"]["step_dialog_ms"] == 950.0
    assert b["scenarios"]["S4"]["export_3mf_normal"]["throughput_mb_s"] == 2.0
    assert b["scenarios"]["S6"]["dialogs"]["median_ms"] == 600.0
    assert b["models"][0]["format"] == "STEP" and b["models"][0]["step_dialog_ms"] == 950.0

    # Ingest CLI run directories directly (S4 STL + S5_COMPUTE with GPU)
    run_stl = tmp_path / "run_stl"
    run_stl.mkdir()
    (run_stl / "meta.json").write_text(json.dumps({"scenario": "S4", "sample": "M1"}), encoding="utf-8")
    (run_stl / "result.json").write_text(
        json.dumps({"duration_ms": 400.0, "metrics": {"format": "stl", "size_mb": 4.6, "export_mb_s": 11.5}}),
        encoding="utf-8",
    )
    slot_stl, b2 = perf_store.ingest_cli_run(store, "250-197-test", run_stl)
    assert slot_stl == "S4.export_stl"
    assert b2["scenarios"]["S4"]["export_stl"]["sample"] == "M1"
    assert b2["scenarios"]["S4"]["export_stl"]["throughput_mb_s"] == 11.5

    run_s5c = tmp_path / "run_s5c"
    run_s5c.mkdir()
    (run_s5c / "meta.json").write_text(json.dumps({"scenario": "S5_COMPUTE", "sample": "M7"}), encoding="utf-8")
    (run_s5c / "result.json").write_text(
        json.dumps({
            "duration_ms": 15000.0,
            "metrics": {
                "sampling": {"cpu_peak_pct": 980.0, "private_peak_mb": 3700.0, "threads_peak": 120, "handles_peak": 3200},
                "gpu": {"gpu_util_peak_pct": 18.5, "vram_shared_peak_mb": 512.0},
            },
        }),
        encoding="utf-8",
    )
    slot_s5c, b3 = perf_store.ingest_cli_run(store, "250-197-test", run_s5c)
    assert slot_s5c == "S5.compute_m7"
    assert b3["scenarios"]["S5"]["compute_m7"]["gpu_util_pct"] == 18.5
    assert b3["scenarios"]["S5"]["compute_m7"]["vram_shared_mb"] == 512.0
    assert perf_store.validate_store(store) == []


def test_export_web_site_directory_layout(tmp_path: Path) -> None:
    basic = tmp_path / "perf_store_basic"
    full = tmp_path / "perf_store"
    for d in (basic, full):
        d.mkdir()
        (d / "schema.json").write_text(json.dumps(perf_store.build_schema_doc(), ensure_ascii=False), encoding="utf-8")

    s1 = _make_legacy_json(tmp_path / "b_basic.json", "250-196-aaa", "2026-12-01 10:00:00", include_gen=True)
    s2 = _make_legacy_json(tmp_path / "b_full.json", "250-197-bbb", "2026-12-02 10:00:00", include_gen=True)
    perf_store.add_or_merge_build(basic, perf_store.parse_source_to_build(s1, build_id="250-196-aaa"), "b_basic.json")
    perf_store.add_or_merge_build(full, perf_store.parse_source_to_build(s2, build_id="250-197-bbb"), "b_full.json")

    web_dir = tmp_path / "web"
    entry = build_perf_dashboard.export_web_site(
        web_dir=web_dir,
        basic_store_dir=basic,
        full_store_dir=full,
        catalog_path=tmp_path / "missing_catalog.json",
    )
    assert entry == web_dir / "index.html" and entry.is_file()
    assert (web_dir / "data" / "perf_store_basic" / "perf_history.json").is_file()
    assert (web_dir / "data" / "perf_store_basic" / "builds" / "250-196-aaa.json").is_file()
    assert (web_dir / "data" / "perf_store" / "perf_history.json").is_file()
    assert (web_dir / "data" / "perf_store" / "builds" / "250-197-bbb.json").is_file()
    html_txt = entry.read_text(encoding="utf-8")
    assert "./data/perf_store_basic/perf_history.json" in html_txt
    assert "./data/perf_store/perf_history.json" in html_txt
    assert "loadRemoteHistory" in html_txt
