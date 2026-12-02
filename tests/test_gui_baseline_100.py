# -*- coding: utf-8 -*-
"""100 模型真实 GUI / 无头 CLI 基线与对比工具离线单元测试（不启动 Orca）。"""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import compare_gui_baselines as cmp_gui  # noqa: E402
import run_export_cli as cli_batch  # noqa: E402
import run_gui_baseline_100 as gui_batch  # noqa: E402


def _make_gui_row(
    cid: str,
    *,
    ok: bool = True,
    s2: float = 5.0,
    s3: float = 10.0,
    s4: float = 0.5,
    priv: float = 3000.0,
    plates: int = 1,
    printer: str = "Snapmaker U1",
    mode: str = "native",
    fail_stage: str = "",
    reason: str = "",
) -> dict:
    return {
        "id": cid,
        "file": f"{cid}.3mf",
        "sha256": "deadbeef",
        "printer": printer,
        "plates": plates,
        "model_mb": 12.5,
        "ok": ok,
        "fail_stage": fail_stage,
        "config_mode": mode,
        "effective_printer": "Snapmaker U1",
        "effective_process": "0.20mm Standard @Snapmaker U1",
        "exit_method": "graceful" if ok else "crash(-1073740940)",
        "s2_load_s": s2,
        "s2_evidence": "win32_ready" if ok else "",
        "s3_slice_s": s3,
        "s3_evidence": "win32_action_btn_enabled" if ok else "",
        "s4_export_s": s4,
        "export_mb_s": 20.0 if ok else 0.0,
        "total_s2_s4_s": round(s2 + s3 + s4, 2) if ok else 0.0,
        "cpu_peak_pct": 800.0,
        "cpu_mean_pct": 400.0,
        "private_peak_mb": priv,
        "private_mean_mb": priv * 0.7,
        "idle_private_mb": 1600.0,
        "post_load_private_mb": 2000.0,
        "s2_private_peak_mb": 2200.0,
        "s3_private_peak_mb": priv,
        "s4_private_peak_mb": priv * 0.9,
        "ws_peak_mb": priv + 200.0,
        "commit_peak_mb": priv + 400.0,
        "threads_peak": 40,
        "handles_peak": 1200,
        "read_mb_s_peak": 10.0,
        "write_mb_s_peak": 15.0,
        "gcode_mb": 20.0 if ok else 0.0,
        "motion_segments": 500000 if ok else 0,
        "has_end_mark": ok,
        "dialogs": "",
        "reason": reason,
    }


def test_bed_center_parsing():
    assert cli_batch._bed_center(["0x0", "270x0", "270x270", "0x270"]) == (135.0, 135.0)
    assert cli_batch._bed_center(["0x0", "350x0", "350x320", "0x320"]) == (175.0, 160.0)
    assert cli_batch._bed_center([]) is None
    assert cli_batch._bed_center(None) is None
    assert cli_batch._bed_center(["invalid"]) is None


def test_clamp_model_settings_extruders():
    src = (
        '<config>\n'
        '  <object id="1"><metadata key="extruder" value="1"/></object>\n'
        '  <object id="2"><metadata key="extruder" value="4"/></object>\n'
        '  <object id="3"><metadata key="extruder" value="5"/></object>\n'
        '  <object id="4"><metadata key="extruder" value="6"/></object>\n'
        '  <object id="5"><metadata key="extruder" value="0"/></object>\n'
        '</config>'
    )
    out = cli_batch._clamp_model_settings_extruders(src, max_extruders=4)
    assert 'value="1"' in out
    assert 'value="4"' in out
    assert 'value="5"' not in out
    assert 'value="6"' not in out
    assert 'value="0"' not in out
    assert out.count('value="1"') >= 2  # original 1 + remapped 5 + remapped 0
    assert out.count('value="2"') == 1  # remapped 6 -> 2


def test_shift_plate1_model_items():
    xml_in = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">\n'
        '  <build p:UUID="abc">\n'
        '    <item objectid="1" transform="1 0 0 0 1 0 0 0 1 175 160 0" p:UUID="i1"/>\n'
        '    <item objectid="2" transform="1 0 0 0 1 0 0 0 1 200 180 0" p:UUID="i2"/>\n'
        '  </build>\n'
        '</model>'
    )
    out = cli_batch._shift_plate1_model_items(xml_in, {"1"}, -40.0, -25.0)
    assert 'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"' in out
    assert 'p:UUID="abc"' in out
    assert 'objectid="1" transform="1 0 0 0 1 0 0 0 1 135 135 0"' in out
    assert 'objectid="2" transform="1 0 0 0 1 0 0 0 1 200 180 0"' in out


def test_make_u1_normalized_3mf_end_to_end(tmp_path):
    src_3mf = tmp_path / "src_h2d.3mf"
    dst_3mf = tmp_path / "dst_u1.3mf"

    old_cfg = {
        "printable_area": ["0x0", "350x0", "350x320", "0x320"],
        "filament_colour": ["#111111", "#222222", "#333333", "#444444", "#555555", "#666666"],
    }
    model_settings = (
        '<config>\n'
        '  <plate>\n'
        '    <metadata key="plater_id" value="1"/>\n'
        '    <model_instance><metadata key="object_id" value="1"/></model_instance>\n'
        '  </plate>\n'
        '  <plate>\n'
        '    <metadata key="plater_id" value="2"/>\n'
        '    <model_instance><metadata key="object_id" value="2"/></model_instance>\n'
        '  </plate>\n'
        '  <object id="1"><metadata key="extruder" value="6"/></object>\n'
        '</config>'
    )
    model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">\n'
        '  <build p:UUID="b1">\n'
        '    <item objectid="1" transform="1 0 0 0 1 0 0 0 1 175 160 0" p:UUID="p1"/>\n'
        '    <item objectid="2" transform="1 0 0 0 1 0 0 0 1 175 160 0" p:UUID="p2"/>\n'
        '  </build>\n'
        '</model>'
    )
    with zipfile.ZipFile(src_3mf, "w") as z:
        z.writestr("Metadata/project_settings.config", json.dumps(old_cfg))
        z.writestr("Metadata/model_settings.config", model_settings)
        z.writestr("3D/3dmodel.model", model_xml)

    base_u1_cfg = {
        "printer_model": "Snapmaker U1",
        "printable_area": ["0x0", "270x0", "270x270", "0x270"],
    }
    cli_batch.make_u1_normalized_3mf(src_3mf, dst_3mf, base_u1_cfg)

    with zipfile.ZipFile(dst_3mf, "r") as zout:
        new_cfg = json.loads(zout.read("Metadata/project_settings.config").decode("utf-8"))
        new_ms = zout.read("Metadata/model_settings.config").decode("utf-8")
        new_model = zout.read("3D/3dmodel.model").decode("utf-8")

    assert new_cfg["printer_model"] == "Snapmaker U1"
    assert new_cfg["filament_colour"] == ["#111111", "#222222", "#333333", "#444444"]
    assert '<metadata key="extruder" value="2"/>' in new_ms
    assert 'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"' in new_model
    assert 'objectid="1" transform="1 0 0 0 1 0 0 0 1 135 135 0"' in new_model
    assert 'objectid="2" transform="1 0 0 0 1 0 0 0 1 175 160 0"' in new_model


def test_checkpoint_and_gui_summary_and_render(tmp_path):
    ckpt = tmp_path / "run.checkpoint.jsonl"
    r1_old = _make_gui_row("GC001", s3=12.0)
    r1_new = _make_gui_row("GC001", s3=9.5, plates=1)
    r2 = _make_gui_row("GC002", s3=45.0, plates=2, printer="Bambu Lab H2D", mode="u1_normalized")
    r3 = _make_gui_row("GC039", ok=False, s3=0.0, s4=0.0, fail_stage="S3_slice", reason="S3 切片期间进程异常退出")
    ckpt.write_text(
        json.dumps(r1_old) + "\n\nnot-json\n" + json.dumps(r1_new) + "\n" + json.dumps(r2) + "\n" + json.dumps(r3) + "\n",
        encoding="utf-8",
    )
    loaded = gui_batch._load_checkpoint(ckpt)
    assert set(loaded) == {"GC001", "GC002", "GC039"}
    assert loaded["GC001"]["s3_slice_s"] == 9.5

    rows = [loaded["GC001"], loaded["GC002"], loaded["GC039"]]
    summary = gui_batch.compute_gui_summary(rows)
    assert summary["total"] == 3
    assert summary["passed"] == 2
    assert summary["failed"] == 1
    assert summary["single_plate_cases"] == 2
    assert summary["multi_plate_cases"] == 1
    assert summary["s3_slice_s"]["median"] == 27.25
    assert summary["s3_buckets"][0] == {"bucket": "<10s", "count": 1, "pct": 50.0}
    assert summary["failure_breakdown"][0]["count"] == 1

    meta = {
        "generated": "2026-12-02 11:00:00",
        "hostname": "TEST-HOST",
        "os": "Windows-11",
        "cpu": "Test CPU",
        "ram_gb": 32.0,
        "memory_speed_mt_s": 6400,
        "disk_model": "NVMe",
        "gpu": [{"Name": "TestGPU"}],
        "fingerprint_id": "abc123",
        "exe": "snapmaker-orca.exe",
        "exe_size_mb": 0.4,
        "exe_mtime": "2026-12-02 10:00:00",
        "exe_sha256_16": "0123456789abcdef",
        "source_dir": str(tmp_path),
        "total_cases": 3,
        "memory_metric": "Private Bytes",
        "regression_rule": "耗时黄线 +5%/红线 +8%",
    }
    csv_p = tmp_path / "out.csv"
    md_p = tmp_path / "out.md"
    html_p = tmp_path / "out.html"
    gui_batch.write_gui_csv(rows, csv_p)
    gui_batch.write_gui_markdown(rows, meta, {}, summary, md_p)
    gui_batch.write_gui_html(rows, meta, {}, summary, html_p)

    assert "GC001" in csv_p.read_text(encoding="utf-8-sig")
    md_txt = md_p.read_text(encoding="utf-8")
    assert "耗时黄线 +5%/红线 +8%" in md_txt
    assert "GC039" in md_txt
    html_txt = html_p.read_text(encoding="utf-8")
    assert "S3 GUI 切片速度中位数" in html_txt


def test_suppress_memory_warning_restores_on_normal_and_exception(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    conf = tmp_path / "Snapmaker_Orca" / "Snapmaker_Orca.conf"
    conf.parent.mkdir(parents=True)
    orig = b'{\n    "app": {\n        "show_memory_usage_warning" : true,\n        "other": 1\n    }\n}\n# MD5 checksum ABCD\n'
    conf.write_bytes(orig)

    with gui_batch._suppress_memory_warning() as changed:
        assert changed is True
        inside = conf.read_text(encoding="utf-8")
        assert '"show_memory_usage_warning" : false' in inside
    assert conf.read_bytes() == orig

    with pytest.raises(RuntimeError):
        with gui_batch._suppress_memory_warning() as changed2:
            assert changed2 is True
            assert '"show_memory_usage_warning" : false' in conf.read_text(encoding="utf-8")
            raise RuntimeError("boom")
    assert conf.read_bytes() == orig


def test_compare_gui_baselines_pass_and_regression():
    base = {
        "meta": {"exe_sha256_16": "base"},
        "s1_hot_startup": {
            "valid_n": 5,
            "visible_s": {"median": 16.0},
            "interactive_s": {"median": 16.5},
            "private_peak_mb": {"median": 1700.0},
        },
        "summary": {
            "total": 3,
            "passed": 3,
            "s3_slice_s": {"median": 20.0, "mean": 20.0, "p90": 30.0, "p95": 30.0, "max": 30.0},
            "s2_load_s": {"median": 5.0, "p90": 7.0},
            "s4_export_s": {"median": 0.5},
            "private_peak_mb": {"median": 3000.0, "p90": 4000.0, "max": 4000.0},
        },
        "rows": [
            _make_gui_row("GC001", s3=10.0, priv=2500.0),
            _make_gui_row("GC002", s3=20.0, priv=3000.0),
            _make_gui_row("GC003", s3=30.0, priv=4000.0),
        ],
    }

    self_diff = cmp_gui.compare_reports(base, base)
    assert self_diff["verdict"] == "PASS"
    assert self_diff["summary"]["s3_slice_s"]["median"]["delta_pct"] == 0.0
    assert self_diff["new_failures"] == []

    cand = {
        "meta": {"exe_sha256_16": "cand"},
        "s1_hot_startup": {
            "valid_n": 5,
            "visible_s": {"median": 16.2},
            "interactive_s": {"median": 16.7},
            "private_peak_mb": {"median": 1720.0},
        },
        "summary": {
            "total": 3,
            "passed": 2,
            "s3_slice_s": {"median": 24.0, "mean": 24.0, "p90": 24.0, "p95": 24.0, "max": 24.0},
            "s2_load_s": {"median": 5.2, "p90": 7.2},
            "s4_export_s": {"median": 0.52},
            "private_peak_mb": {"median": 3300.0, "p90": 4100.0, "max": 4100.0},
        },
        "rows": [
            _make_gui_row("GC001", s3=15.0, priv=2700.0),  # +50% slowdown
            _make_gui_row("GC002", s3=14.0, priv=2900.0),  # -30% speedup
            _make_gui_row("GC003", ok=False, s3=0.0, fail_stage="S3_slice", reason="crash"),
        ],
    }

    reg = cmp_gui.compare_reports(base, cand)
    assert reg["verdict"] == "REGRESSION"
    assert len(reg["new_failures"]) == 1 and reg["new_failures"][0]["id"] == "GC003"
    assert reg["s3_regressions"][0]["id"] == "GC001"
    assert reg["s3_improvements"][0]["id"] == "GC002"
    md = cmp_gui.render_markdown(reg, "base_v1", "cand_v2")
    assert "Top 10 S3 切片退化模型" in md
    assert "GC001" in md
    assert "GC003" in md
