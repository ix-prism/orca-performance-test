"""项目类 3MF 的打印机归一（U1 标准化副本）与切片前预置策略 —— 引擎与批量脚本共用。

来源：scripts/run_export_cli.py（真机验证）。不在 GUI 里切下拉（X99 150% 缩放下工艺下拉弹层出不来），
而是：
- 原生 Snapmaker 工程：原样打开，切片用工程自带的打印机 / 工艺 / 耗材（文件 sha256 固定即口径固定）；
- 第三方机型工程（Bambu 等）：生成临时副本，只把 Metadata/project_settings.config 换成从被测包
  内置 profiles 递归展平的 Snapmaker U1 (0.4 nozzle) + 0.20mm Standard + Generic PLA ×4，
  同时按热床中心重居中第 1 盘、把超过 4 的挤出机槽位映射到 1..4；记 config_mode=u1_normalized。
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

_PROFILE_META_KEYS = {
    "type",
    "name",
    "from",
    "setting_id",
    "instantiation",
    "compatible_printers",
    "compatible_printers_condition",
    "compatible_prints",
    "compatible_prints_condition",
    "filament_id",
    "description",
    "renamed_from",
    "inherits",
}
_DEFAULT_FILAMENT_COLOURS = ["#FF8000", "#00AE42", "#0078D7", "#E53935"]


def _flatten_profile(kind_dir: Path, filename: str, seen: set[str] | None = None) -> dict[str, Any]:
    seen = seen or set()
    if filename in seen:
        return {}
    seen.add(filename)
    path = kind_dir / filename
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    inh = data.get("inherits")
    if inh:
        parent_file = inh if inh.endswith(".json") else f"{inh}.json"
        if (kind_dir / parent_file).exists():
            base = _flatten_profile(kind_dir, parent_file, seen)
            base.update(data)
            data = base
    return data


def build_u1_project_settings(exe_path: Path) -> dict[str, Any]:
    """从便携版内置 Snapmaker profiles 递归展平构造完整的 U1 4 槽 project_settings.config。"""
    res_root = exe_path.parent / "resources" / "profiles" / "Snapmaker"
    machine = _flatten_profile(res_root / "machine", "Snapmaker U1 (0.4 nozzle).json")
    process = _flatten_profile(res_root / "process", "0.20mm Standard @Snapmaker U1 (0.4 nozzle).json")
    filament = _flatten_profile(res_root / "filament", "Generic PLA @U1 0.4 nozzle.json")

    merged: dict[str, Any] = {}
    merged.update(machine)
    merged.update(process)
    for fk, val in filament.items():
        if fk in _PROFILE_META_KEYS:
            continue
        slot_val = val[0] if isinstance(val, list) and val else val
        if slot_val is not None:
            merged[fk] = [slot_val] * 4

    merged["version"] = "2.4.2"
    merged["from"] = "project"
    merged["printer_settings_id"] = machine.get("name", "Snapmaker U1 (0.4 nozzle)")
    merged["print_settings_id"] = process.get("name", "0.20mm Standard @Snapmaker U1 (0.4 nozzle)")
    merged["filament_settings_id"] = [filament.get("name", "Generic PLA @U1 0.4 nozzle")] * 4
    merged["filament_colour"] = list(_DEFAULT_FILAMENT_COLOURS)
    for meta_k in _PROFILE_META_KEYS:
        if meta_k != "from":
            merged.pop(meta_k, None)
    return merged


def _bed_center(area: Any) -> tuple[float, float] | None:
    if not isinstance(area, list) or len(area) < 3:
        return None
    xs: list[float] = []
    ys: list[float] = []
    for pt in area:
        if isinstance(pt, str) and "x" in pt.lower():
            a, b = pt.lower().split("x", 1)
            try:
                xs.append(float(a))
                ys.append(float(b))
            except ValueError:
                continue
    if not xs or not ys:
        return None
    return (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0


def _clamp_model_settings_extruders(ms_text: str, max_extruders: int = 4) -> str:
    def _repl(m: re.Match[str]) -> str:
        val = int(m.group(2))
        if 1 <= val <= max_extruders:
            return m.group(0)
        mapped = ((max(1, val) - 1) % max_extruders) + 1
        return f"{m.group(1)}{mapped}{m.group(3)}"

    return re.sub(r'(<metadata\s+key="extruder"\s+value=")(\d+)("\s*/?>)', _repl, ms_text)


def _shift_plate1_model_items(model_xml: str, plate1_obj_ids: set[str], dx: float, dy: float) -> str:
    if not plate1_obj_ids or (abs(dx) <= 1.0 and abs(dy) <= 1.0):
        return model_xml

    def _shift_item(m: re.Match[str]) -> str:
        tag = m.group(0)
        oid_m = re.search(r'\bobjectid="([^"]+)"', tag)
        if not oid_m or oid_m.group(1) not in plate1_obj_ids:
            return tag
        tr_m = re.search(r'(\btransform=")([^"]+)(")', tag)
        if not tr_m:
            return tag
        parts = tr_m.group(2).split()
        if len(parts) < 12:
            return tag
        try:
            parts[9] = f"{float(parts[9]) + dx:.6f}".rstrip("0").rstrip(".")
            parts[10] = f"{float(parts[10]) + dy:.6f}".rstrip("0").rstrip(".")
        except ValueError:
            return tag
        new_tr = tr_m.group(1) + " ".join(parts) + tr_m.group(3)
        return tag[: tr_m.start()] + new_tr + tag[tr_m.end():]

    return re.sub(r"<item\b[^>]*>", _shift_item, model_xml)


def make_u1_normalized_3mf(src_3mf: Path, dst_3mf: Path, base_u1_cfg: dict[str, Any]) -> Path:
    """生成替换过 Metadata/project_settings.config 的临时 U1 标准化 3MF（严禁直接删掉该文件）。

    同时处理大热床（如 H2D 350x320 / H2C 330x320）切到 U1（270x270）时的第 1 盘坐标重居中，
    以及超 4 挤出机槽位的 extruder 编号映射（正则原地替换，不重写 XML 命名空间）。
    """
    proj_cfg = dict(base_u1_cfg)
    u1_center = _bed_center(base_u1_cfg.get("printable_area")) or (135.5, 136.0)
    dx = dy = 0.0
    plate1_ids: set[str] = set()

    with zipfile.ZipFile(src_3mf, "r") as zin:
        names = set(zin.namelist())
        if "Metadata/project_settings.config" in names:
            try:
                old_cfg = json.loads(zin.read("Metadata/project_settings.config").decode("utf-8-sig", errors="replace"))
                src_cols = old_cfg.get("filament_colour")
                if isinstance(src_cols, list) and src_cols:
                    cols = [c for c in src_cols if isinstance(c, str)][:4]
                    if cols:
                        proj_cfg["filament_colour"] = cols + _DEFAULT_FILAMENT_COLOURS[len(cols):]
                src_center = _bed_center(old_cfg.get("printable_area"))
                if src_center is not None:
                    dx = u1_center[0] - src_center[0]
                    dy = u1_center[1] - src_center[1]
            except Exception:
                pass

        if "Metadata/model_settings.config" in names and (abs(dx) > 1.0 or abs(dy) > 1.0):
            try:
                ms_root = ET.fromstring(zin.read("Metadata/model_settings.config"))
                plates = ms_root.findall(".//plate")
                if plates:
                    plate1_ids = {
                        m.attrib["value"]
                        for inst in plates[0].findall("model_instance")
                        for m in inst.findall("metadata")
                        if m.attrib.get("key") == "object_id" and "value" in m.attrib
                    }
            except Exception:
                plate1_ids = set()

        with zipfile.ZipFile(dst_3mf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == "Metadata/project_settings.config":
                    continue
                raw = zin.read(item.filename)
                if item.filename == "Metadata/model_settings.config":
                    txt = _clamp_model_settings_extruders(raw.decode("utf-8", errors="replace"), 4)
                    raw = txt.encode("utf-8")
                elif item.filename == "3D/3dmodel.model" and plate1_ids and (abs(dx) > 1.0 or abs(dy) > 1.0):
                    txt = _shift_plate1_model_items(raw.decode("utf-8", errors="replace"), plate1_ids, dx, dy)
                    raw = txt.encode("utf-8")
                zout.writestr(item, raw)
            zout.writestr(
                "Metadata/project_settings.config",
                json.dumps(proj_cfg, ensure_ascii=False, indent=2).encode("utf-8"),
            )
    return dst_3mf


def project_printer(path: Path) -> str:
    """3MF 工程自带的打印机预设名（project_settings.config 的 printer_settings_id / printer_model）；
    非工程文件（STL / STEP / 无配置的裸 3MF）返回空串。"""
    p = Path(path)
    if p.suffix.lower() != ".3mf":
        return ""
    try:
        with zipfile.ZipFile(p) as z:
            if "Metadata/project_settings.config" not in z.namelist():
                return ""
            cfg = json.loads(z.read("Metadata/project_settings.config").decode("utf-8-sig", errors="replace"))
    except (OSError, zipfile.BadZipFile, ValueError):
        return ""
    name = cfg.get("printer_settings_id") or cfg.get("printer_model") or ""
    return name[0] if isinstance(name, list) and name else str(name)


def slice_input(src: Path, work_dir: Path, exe_path: str | Path) -> tuple[Path, str, str]:
    """切片 / 导出前预置用的输入文件：返回 (路径, config_mode, 工程原打印机)。

    native        Snapmaker 工程或非工程文件，原样使用；
    u1_normalized 第三方机型工程，返回 work_dir 下的 U1 标准化副本（正本不动）。"""
    src = Path(src)
    printer = project_printer(src)
    if not printer or printer.lower().startswith("snapmaker"):
        return src, "native", printer
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    dst = make_u1_normalized_3mf(src, work_dir / src.name, build_u1_project_settings(Path(exe_path)))
    return dst, "u1_normalized", printer
