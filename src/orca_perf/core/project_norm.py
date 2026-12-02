"""项目类 3MF 的打印机归一（U1 标准化副本）与切片前预置策略 —— 引擎与批量脚本共用。

来源：scripts/run_export_cli.py（真机验证）。不在 GUI 里切下拉（X99 150% 缩放下工艺下拉弹层出不来），
而是：
- 原生 Snapmaker 工程：原样打开，切片用工程自带的打印机 / 工艺 / 耗材（文件 sha256 固定即口径固定）；
- 第三方机型工程（Bambu 等）：生成临时副本，只把 Metadata/project_settings.config 换成从被测包
  内置 profiles 递归展平的 Snapmaker U1 (0.4 nozzle) + 0.20mm Standard + Generic PLA ×4，
  同时按热床中心重居中第 1 盘、把超过 4 的挤出机槽位映射到 1..4；记 config_mode=u1_normalized。

安全：3MF 工程可以携带 post_process（导出 G-code 时由 Orca 执行的外部脚本）。送进被测程序的输入一律
保证 post_process 为空——原生工程带脚本时改用清空后的工作副本（正本不动），U1 标准化副本强制为空。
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
    merged["post_process"] = []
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
    proj_cfg["post_process"] = []          # 不执行任何外部脚本（见模块说明）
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


_PROJECT_CFG = "Metadata/project_settings.config"


def read_project_settings(path: Path) -> dict[str, Any] | None:
    """3MF 工程的 project_settings.config；非工程文件（STL / STEP / 无配置的裸 3MF / 读不了）返回 None。"""
    p = Path(path)
    if p.suffix.lower() != ".3mf":
        return None
    try:
        with zipfile.ZipFile(p) as z:
            if _PROJECT_CFG not in z.namelist():
                return None
            cfg = json.loads(z.read(_PROJECT_CFG).decode("utf-8-sig", errors="replace"))
    except (OSError, zipfile.BadZipFile, ValueError):
        return None
    return cfg if isinstance(cfg, dict) else None


def _first(v: Any) -> str:
    return str(v[0]) if isinstance(v, list) and v else ("" if v is None or isinstance(v, list) else str(v))


def project_printer(path: Path) -> str:
    """3MF 工程自带的打印机预设名（project_settings.config 的 printer_settings_id / printer_model）；
    非工程文件（STL / STEP / 无配置的裸 3MF）返回空串。"""
    cfg = read_project_settings(path)
    if not cfg:
        return ""
    return _first(cfg.get("printer_settings_id") or cfg.get("printer_model") or "")


def post_process_scripts(cfg: dict[str, Any] | None) -> list[str]:
    """配置里的非空 post_process 条目（Orca 存为字符串列表，也兼容单字符串 / 分号换行分隔）。"""
    raw = (cfg or {}).get("post_process")
    items = raw if isinstance(raw, list) else [raw] if raw else []
    out: list[str] = []
    for it in items:
        for line in re.split(r"[;\n]", str(it or "")):
            if line.strip():
                out.append(line.strip())
    return out


# 导出后必须与 G-code 配置块一致的关键工艺 / 机器参数（工程里有才核）
CRITICAL_KEYS = ("layer_height", "initial_layer_print_height", "wall_loops", "top_shell_layers",
                 "bottom_shell_layers", "sparse_infill_density", "sparse_infill_pattern", "enable_support",
                 "support_type", "nozzle_diameter", "printable_area", "printable_height")


def _is_system_preset(exe_path: str | Path | None, kind: str, name: str) -> bool:
    if not exe_path or not name:
        return False
    root = Path(exe_path).parent / "resources" / "profiles"
    return any(root.glob(f"*/{kind}/{glob_escape(name)}.json"))


def glob_escape(name: str) -> str:
    return "".join(f"[{c}]" if c in "[]*?" else c for c in name)


def _flat(v: Any) -> str | None:
    """工程值 → 与 G-code 配置块同口径的字符串（列表按逗号连接）；含换行的长文本（自定义 G-code）不核。"""
    if isinstance(v, list):
        v = ",".join(str(x) for x in v)
    if v is None:
        return None
    v = str(v)
    return None if "\n" in v else v


def expectation(path: Path, exe_path: str | Path | None = None) -> dict[str, Any]:
    """送进被测程序的工程「应当被实际使用」的预设与参数，供导出后与 G-code 配置块核对。

    ids    ：工程声明的预设是被测包的系统预设时，G-code 里的 *_settings_id 必须一致；
             作者自建预设（执行机上不存在）Orca 会按父预设 + 修改载入，id 变成父预设名，故不核 id；
    values ：工程改过的工艺 / 机器参数（different_settings_to_system 的首项与末项）+ CRITICAL_KEYS，
             无论 id 是否一致都要逐项相同——参数被换掉才是真正的「悄悄换预设」。
    非工程文件返回 {}（由调用方用 GUI 读到的打印机兜底）。"""
    cfg = read_project_settings(path)
    if not cfg:
        return {}
    ids = {}
    for key, kind in (("printer_settings_id", "machine"), ("print_settings_id", "process")):
        name = _first(cfg.get(key))
        if name and _is_system_preset(exe_path, kind, name):
            ids[key] = name
    changed: list[str] = []
    diff = cfg.get("different_settings_to_system")
    if isinstance(diff, list) and diff:
        for entry in {0, len(diff) - 1}:                 # 首项 = 工艺，末项 = 机器；中间为各耗材槽，不核
            changed += [k for k in str(diff[entry] or "").split(";") if k]
    values = {}
    for k in dict.fromkeys(changed + list(CRITICAL_KEYS)):
        if k in cfg and not k.endswith("_gcode") and (fv := _flat(cfg[k])) is not None:
            values[k] = fv
    return {"ids": ids, "values": values,
            "declared": {k: _first(cfg.get(k)) for k in ("printer_settings_id", "print_settings_id")}}


def _copy_with_project_settings(src: Path, dst: Path, cfg: dict[str, Any]) -> Path:
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename != _PROJECT_CFG:
                zout.writestr(item, zin.read(item.filename))
        zout.writestr(_PROJECT_CFG, json.dumps(cfg, ensure_ascii=False, indent=2).encode("utf-8"))
    return dst


def safe_input(src: Path, work_dir: Path) -> tuple[Path, list[str]]:
    """原生输入的安全副本：工程带 post_process 时在 work_dir 生成清空后的副本，返回 (路径, 被清掉的脚本)；
    不带脚本（绝大多数）原样返回 (src, [])，不复制。"""
    src = Path(src)
    cfg = read_project_settings(src)
    scripts = post_process_scripts(cfg)
    if not scripts:
        return src, []
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    cfg = dict(cfg or {})
    cfg["post_process"] = []
    return _copy_with_project_settings(src, work_dir / src.name, cfg), scripts


def prepare_input(src: Path, work_dir: Path, exe_path: str | Path) -> dict[str, Any]:
    """切片 / 导出前预置用的输入：{path, config_mode, source_printer, post_process_blanked, expect}。

    native        Snapmaker 工程或非工程文件，原样使用（带 post_process 时用清空后的副本）；
    u1_normalized 第三方机型工程，work_dir 下的 U1 标准化副本（正本不动）。"""
    src = Path(src)
    printer = project_printer(src)
    if not printer or printer.lower().startswith("snapmaker"):
        path, blanked = safe_input(src, work_dir)
        mode = "native"
    else:
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        blanked = post_process_scripts(read_project_settings(src))
        path = make_u1_normalized_3mf(src, work_dir / src.name, build_u1_project_settings(Path(exe_path)))
        mode = "u1_normalized"
    return {"path": path, "config_mode": mode, "source_printer": printer,
            "post_process_blanked": blanked, "expect": expectation(path, exe_path)}


def slice_input(src: Path, work_dir: Path, exe_path: str | Path) -> tuple[Path, str, str]:
    """prepare_input 的简版：(路径, config_mode, 工程原打印机)。"""
    r = prepare_input(src, work_dir, exe_path)
    return r["path"], r["config_mode"], r["source_printer"]
