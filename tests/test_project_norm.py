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
