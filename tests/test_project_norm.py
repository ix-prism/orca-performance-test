"""S3/S4 预置策略（core/project_norm）：原生 Snapmaker 工程原样、第三方机型 U1 标准化副本（离线）。"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from orca_perf.core import project_norm as pn


def _project(path: Path, printer: str, area=None) -> Path:
    cfg = {"printer_settings_id": printer, "filament_colour": ["#111111", "#222222"]}
    if area:
        cfg["printable_area"] = area
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("3D/3dmodel.model", '<model><build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 100 100 0"/></build></model>')
        z.writestr("Metadata/project_settings.config", json.dumps(cfg))
        z.writestr("Metadata/model_settings.config",
                   '<config><plate><model_instance><metadata key="object_id" value="1"/></model_instance></plate>'
                   '<object id="1"><metadata key="extruder" value="7"/></object></config>')
    return path


def _fake_exe(tmp: Path) -> Path:
    root = tmp / "pkg" / "resources" / "profiles" / "Snapmaker"
    for kind, name, data in (
        ("machine", "Snapmaker U1 (0.4 nozzle).json",
         {"name": "Snapmaker U1 (0.4 nozzle)", "printable_area": ["0.5x1", "270.5x1", "270.5x271", "0.5x271"]}),
        ("process", "0.20mm Standard @Snapmaker U1 (0.4 nozzle).json",
         {"name": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)", "layer_height": "0.2"}),
        ("filament", "Generic PLA @U1 0.4 nozzle.json", {"name": "Generic PLA @U1 0.4 nozzle", "nozzle_temperature": ["220"]}),
    ):
        (root / kind).mkdir(parents=True, exist_ok=True)
        (root / kind / name).write_text(json.dumps(data), encoding="utf-8")
    exe = tmp / "pkg" / "snapmaker-orca.exe"
    exe.write_bytes(b"")
    return exe


def test_project_printer_and_non_projects(tmp_path):
    p = _project(tmp_path / "a.3mf", "Bambu Lab P1S 0.4 nozzle")
    assert pn.project_printer(p) == "Bambu Lab P1S 0.4 nozzle"
    stl = tmp_path / "cube.stl"
    stl.write_bytes(b"\0" * 84)
    assert pn.project_printer(stl) == ""
    bare = tmp_path / "bare.3mf"
    with zipfile.ZipFile(bare, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
    assert pn.project_printer(bare) == ""


def test_native_snapmaker_project_is_used_as_is(tmp_path):
    src = _project(tmp_path / "u1.3mf", "Snapmaker U1 (0.4 nozzle)")
    path, mode, printer = pn.slice_input(src, tmp_path / "work", _fake_exe(tmp_path))
    assert path == src and mode == "native" and printer.startswith("Snapmaker U1")
    assert not (tmp_path / "work").exists()


def test_third_party_project_gets_u1_normalized_copy(tmp_path):
    src = _project(tmp_path / "p1s.3mf", "Bambu Lab P1S 0.4 nozzle", area=["0x0", "256x0", "256x256", "0x256"])
    before = src.read_bytes()
    path, mode, printer = pn.slice_input(src, tmp_path / "work", _fake_exe(tmp_path))
    assert mode == "u1_normalized" and printer.startswith("Bambu") and path != src
    assert src.read_bytes() == before                     # 正本不动
    with zipfile.ZipFile(path) as z:
        cfg = json.loads(z.read("Metadata/project_settings.config"))
        ms = z.read("Metadata/model_settings.config").decode()
        model = z.read("3D/3dmodel.model").decode()
    assert cfg["printer_settings_id"] == "Snapmaker U1 (0.4 nozzle)"
    assert cfg["print_settings_id"] == "0.20mm Standard @Snapmaker U1 (0.4 nozzle)"
    assert cfg["filament_colour"][:2] == ["#111111", "#222222"]      # 保留工程颜色
    assert 'key="extruder" value="3"' in ms                         # 7 → 映射到 1..4
    assert "100 100 0" not in model                                  # 第 1 盘按热床中心重居中


# ---------------------------------------------------------------- post_process 屏蔽 / 实际预设核对

def _project_cfg(path: Path, cfg: dict) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
        z.writestr("Metadata/project_settings.config", json.dumps(cfg))
    return path


def _gcode(path: Path, cfg: dict) -> Path:
    body = "G1 X1 Y1\n" * 60 + "; CONFIG_BLOCK_START\n"
    body += "".join(f"; {k} = {v}\n" for k, v in cfg.items()) + "; CONFIG_BLOCK_END\n"
    path.write_text(body, encoding="utf-8")
    return path


def test_native_project_with_post_process_gets_blanked_copy(tmp_path):
    src = _project_cfg(tmp_path / "u1.3mf", {"printer_settings_id": "Snapmaker U1 (0.4 nozzle)",
                                            "post_process": ["C:/evil.exe --x"]})
    before = src.read_bytes()
    r = pn.prepare_input(src, tmp_path / "work", _fake_exe(tmp_path))
    assert r["config_mode"] == "native" and r["path"] != src
    assert r["post_process_blanked"] == ["C:/evil.exe --x"]
    assert pn.read_project_settings(r["path"])["post_process"] == []
    assert src.read_bytes() == before                                    # 正本不动


def test_native_project_without_post_process_is_not_copied(tmp_path):
    src = _project_cfg(tmp_path / "u1.3mf", {"printer_settings_id": "Snapmaker U1 (0.4 nozzle)",
                                            "post_process": []})
    path, blanked = pn.safe_input(src, tmp_path / "work")
    assert path == src and blanked == [] and not (tmp_path / "work").exists()


def test_u1_normalized_copy_never_carries_post_process(tmp_path):
    src = _project(tmp_path / "p1s.3mf", "Bambu Lab P1S 0.4 nozzle")
    r = pn.prepare_input(src, tmp_path / "work", _fake_exe(tmp_path))
    assert r["config_mode"] == "u1_normalized"
    assert pn.read_project_settings(r["path"])["post_process"] == []
    # 标准化副本声明的是被测包系统预设 → id 必须核
    assert r["expect"]["ids"] == {"printer_settings_id": "Snapmaker U1 (0.4 nozzle)",
                                  "print_settings_id": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)"}


def test_expectation_skips_ids_of_author_presets_but_checks_changed_values(tmp_path):
    """作者自建工艺（执行机上不存在）：Orca 按父预设 + 修改载入，id 不核，但改过的参数必须一致。"""
    exe = _fake_exe(tmp_path)
    src = _project_cfg(tmp_path / "gc042.3mf", {
        "printer_settings_id": "Snapmaker U1 (0.4 nozzle)",
        "print_settings_id": "0.20 Standard @Snapmaker U1 (0.4 nozzle)",       # 少了 mm：自建预设
        "different_settings_to_system": ["enable_support;sparse_infill_density", "", ""],
        "enable_support": "1", "sparse_infill_density": "12%", "layer_height": "0.2",
        "nozzle_diameter": ["0.4", "0.4"], "machine_start_gcode": "G28\nG1",
    })
    e = pn.expectation(src, exe)
    assert e["ids"] == {"printer_settings_id": "Snapmaker U1 (0.4 nozzle)"}
    assert e["values"] == {"enable_support": "1", "sparse_infill_density": "12%",
                           "layer_height": "0.2", "nozzle_diameter": "0.4,0.4"}

    from orca_perf.parser import gcode_check as gc
    good = _gcode(tmp_path / "ok.gcode", {
        "printer_settings_id": "Snapmaker U1 (0.4 nozzle)",
        "print_settings_id": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)",   # 父预设名：允许
        "enable_support": "1", "sparse_infill_density": "12%", "layer_height": "0.20",
        "nozzle_diameter": "0.4,0.4,0.4,0.4", "post_process": ""})
    r = gc.verify_presets(good, e)
    assert r.ok and r.checked == 5, r.reason

    bad = _gcode(tmp_path / "bad.gcode", {
        "printer_settings_id": "Snapmaker U1 (0.4 nozzle)", "print_settings_id": "x",
        "enable_support": "0", "sparse_infill_density": "15%", "layer_height": "0.2",
        "nozzle_diameter": "0.4,0.4", "post_process": '"C:/evil.exe"'})
    r = gc.verify_presets(bad, e)
    assert not r.ok
    assert {m["key"] for m in r.mismatches} == {"enable_support", "sparse_infill_density", "post_process"}


def test_verify_presets_without_config_block_or_wrong_printer(tmp_path):
    from orca_perf.parser import gcode_check as gc
    bare = tmp_path / "bare.gcode"
    bare.write_text("G1 X1\n" * 60, encoding="utf-8")
    assert not gc.verify_presets(bare, {}, printer_prefix="Snapmaker U1").ok
    other = _gcode(tmp_path / "o.gcode", {"printer_settings_id": "Bambu Lab P1S 0.4 nozzle", "post_process": ""})
    r = gc.verify_presets(other, {}, printer_prefix="Snapmaker U1")
    assert not r.ok and r.mismatches[0]["key"] == "printer_settings_id"


def test_read_config_block_from_large_tail(tmp_path):
    """配置块在大文件末尾：从尾部按块向前读，不整文件扫描。"""
    from orca_perf.parser import gcode_check as gc
    p = tmp_path / "big.gcode"
    with open(p, "w", encoding="utf-8") as f:
        f.write("G1 X1 Y1 E0.1\n" * 200_000)
        f.write("; CONFIG_BLOCK_START\n; layer_height = 0.2\n; CONFIG_BLOCK_END\n")
    assert gc.read_config_block(p) == {"layer_height": "0.2"}
