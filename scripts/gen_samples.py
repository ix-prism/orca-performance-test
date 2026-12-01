# -*- coding: utf-8 -*-
"""样本参数化生成器 —— 方案 4.2「优先用脚本参数化生成样本，保证可复现」。

生成 M1/M2/M3(面数档)/M5/M6(组件)/M7；M4 重档需 --with-m4；M8 需 CAD 导出（说明）；
M9 由切片产物派生（--derive-m9 调 driver 流程，需 GUI）。

用法：
  python scripts/gen_samples.py                 # 生成 M1 M2 M3 M5 M6 M7
  python scripts/gen_samples.py --with-m4       # 追加 M4（百万级，耗时/占盘）
  python scripts/gen_samples.py --only M2 M7    # 选择性生成
  python scripts/gen_samples.py --no-register   # 只生成文件，不回填登记表（默认行为）
  python scripts/gen_samples.py --register      # 回填 config/samples.yaml（旧 cases/ 布局用）

注意：登记表现指向模型仓库 ix-prism/3mf-test-models（M1–M4/M6/M7 是真实工程），本脚本生成的是
程序化对照样本；更新模型仓库：把 cases/ 下产物复制到该仓库 generated/，运行其 tools/build_manifest.py，
再把新 sha256 同步到 samples.yaml 的 *_gen / M5 条目。

产物：cases/ 只读库 + 自动回填 config/samples.yaml（path/sha256/faces）。
所有几何参数固定在本文件，重跑结果确定（可复现）。
"""
from __future__ import annotations

import argparse
import hashlib
import math
import re
import struct
import sys
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CASES = PROJECT_ROOT / "cases"
SAMPLES_YAML = PROJECT_ROOT / "config" / "samples.yaml"

# Snapmaker U1 热床：解析 resources/profiles/Snapmaker/Snapmaker U1_bed.stl
# X[-138,138] Y[-146.5,146.5] → 打印面 276 × 293 mm；M7 摆件留边距用 34mm 间距网格
BED_X, BED_Y = 276.0, 293.0

Tri = tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]


# ---------------------------------------------------------------------------
# 网格构建（纯 Python，参数化 = 可复现）

def uv_sphere(radius: float, segments: int, rings: int) -> list[Tri]:
    tris: list[Tri] = []
    for i in range(rings):
        t0 = math.pi * i / rings
        t1 = math.pi * (i + 1) / rings
        for j in range(segments):
            p0 = 2 * math.pi * j / segments
            p1 = 2 * math.pi * (j + 1) / segments
            def pt(t, p):
                return (radius * math.sin(t) * math.cos(p),
                        radius * math.sin(t) * math.sin(p),
                        radius * math.cos(t))
            a, b = pt(t0, p0), pt(t0, p1)
            c, d = pt(t1, p0), pt(t1, p1)
            tris.append((a, c, d))
            tris.append((a, d, b))
    return tris


def torus(big_r: float, small_r: float, u: int, v: int) -> list[Tri]:
    tris: list[Tri] = []
    def pt(i, j):
        a = 2 * math.pi * i / u
        b = 2 * math.pi * j / v
        return ((big_r + small_r * math.cos(b)) * math.cos(a),
                (big_r + small_r * math.cos(b)) * math.sin(a),
                small_r * math.sin(b))
    for i in range(u):
        for j in range(v):
            a, b = pt(i, j), pt(i + 1, j)
            c, d = pt(i + 1, j + 1), pt(i, j + 1)
            tris.append((a, b, c))
            tris.append((a, c, d))
    return tris


def cylinder(radius: float, height: float, segments: int) -> list[Tri]:
    tris: list[Tri] = []
    top, bot = height, 0.0
    for j in range(segments):
        p0 = 2 * math.pi * j / segments
        p1 = 2 * math.pi * (j + 1) / segments
        x0, y0 = radius * math.cos(p0), radius * math.sin(p0)
        x1, y1 = radius * math.cos(p1), radius * math.sin(p1)
        tris.append(((x0, y0, bot), (x1, y1, bot), (x1, y1, top)))
        tris.append(((x0, y0, bot), (x1, y1, top), (x0, y0, top)))
        tris.append(((0, 0, top), (x1, y1, top), (x0, y0, top)))
        tris.append(((0, 0, bot), (x0, y0, bot), (x1, y1, bot)))
    return tris


def box(sx: float, sy: float, sz: float, cx=0.0, cy=0.0, cz=0.0) -> list[Tri]:
    x, y, z = sx / 2, sy / 2, sz / 2
    v = [(cx - x, cy - y, cz), (cx + x, cy - y, cz), (cx + x, cy + y, cz), (cx - x, cy + y, cz),
         (cx - x, cy - y, cz + sz), (cx + x, cy - y, cz + sz), (cx + x, cy + y, cz + sz), (cx - x, cy + y, cz + sz)]
    f = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
         (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return [(v[a], v[b], v[c]) for a, b, c in f]


def open_thin_box(w: float, d: float, h: float, wall: float,
                  cx=0.0, cy=0.0) -> list[Tri]:
    """开口薄壁盒（无顶无底，四周薄墙）——薄壁+悬垂+细边几何（M5 构件）。"""
    tris: list[Tri] = []
    tris += box(w, wall, h, cx, cy - d / 2 + wall / 2, 0)
    tris += box(w, wall, h, cx, cy + d / 2 - wall / 2, 0)
    tris += box(wall, d - 2 * wall, h, cx - w / 2 + wall / 2, cy, 0)
    tris += box(wall, d - 2 * wall, h, cx + w / 2 - wall / 2, cy, 0)
    return tris


# ---------------------------------------------------------------------------
# 写出器

def write_stl_binary(path: Path, tris: list[Tri]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\0" * 80)
        f.write(struct.pack("<I", len(tris)))
        for a, b, c in tris:
            u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
            v = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
            n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            ln = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2) or 1.0
            f.write(struct.pack("<3f", n[0] / ln, n[1] / ln, n[2] / ln))
            for p in (a, b, c):
                f.write(struct.pack("<3f", *p))
            f.write(struct.pack("<H", 0))


def write_obj(path: Path, tris: list[Tri], name: str = "sample") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"# {name} generated by gen_samples.py\no {name}\n")
        idx = 1
        for a, b, c in tris:
            f.write(f"v {a[0]:.4f} {a[1]:.4f} {a[2]:.4f}\n")
            f.write(f"v {b[0]:.4f} {b[1]:.4f} {b[2]:.4f}\n")
            f.write(f"v {c[0]:.4f} {c[1]:.4f} {c[2]:.4f}\n")
            f.write(f"f {idx} {idx+1} {idx+2}\n")
            idx += 3


_CTYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
</Types>"""

_RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel0"
  Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>"""


def write_3mf(path: Path, objects: list[tuple[list[Tri], tuple[float, float, float], str]]) -> None:
    """最小合法 3MF：objects = [(mesh_tris, (tx,ty,tz), object_name)]，每对象一个 build item。

    同尺寸实例共享同一 object 由调用方复用同一 tris（M7 满盘 49 实例）。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh_xml = []
    for obj_id, (tris, (tx, ty, tz), name) in enumerate(objects, start=1):
        verts, faces = [], []
        seen: dict[tuple, int] = {}
        for tri in tris:
            ids = []
            for p in tri:
                key = (round(p[0], 4), round(p[1], 4), round(p[2], 4))
                vi = seen.get(key)
                if vi is None:
                    vi = len(verts) + 1
                    seen[key] = vi
                    verts.append(key)
                ids.append(vi)
            faces.append(ids)
        vx = "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in verts)
        fx = "".join(f'<triangle v1="{a-1}" v2="{b-1}" v3="{c-1}"/>' for a, b, c in faces)
        mesh_xml.append(
            f'<object id="{obj_id}" type="model" name="{name}">'
            f'<mesh><vertices>{vx}</vertices><triangles>{fx}</triangles></mesh></object>')
    # 几何已在生成时平移到位，build item 不再携带 transform（避免双偏移）
    items = "".join(f'<item objectid="{i}"/>' for i in range(1, len(objects) + 1))
    model = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        f"<resources>{''.join(mesh_xml)}</resources>"
        f"<build>{items}</build></model>")
    # 固定 zip 条目时间戳与属性：writestr(name) 会写入当前时间，导致每次生成的 sha256 不同
    def _entry(name: str) -> zipfile.ZipInfo:
        zi = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        zi.compress_type = zipfile.ZIP_DEFLATED
        zi.external_attr = 0o644 << 16
        return zi

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(_entry("[Content_Types].xml"), _CTYPES)
        z.writestr(_entry("_rels/.rels"), _RELS)
        z.writestr(_entry("3D/3dmodel.model"), model)


# 3MF 的 build item transform：先把网格平移到目标位置（简化：直接顶点级平移由写前变换完成）
def translated(tris: list[Tri], dx: float, dy: float, dz: float) -> list[Tri]:
    return [tuple((p[0] + dx, p[1] + dy, p[2] + dz) for p in tri) for tri in tris]


# ---------------------------------------------------------------------------
# 各样本生成

def gen_m1() -> list[Path]:
    tris = uv_sphere(radius=25, segments=256, rings=128)
    p = CASES / "models/M1/M1_small.stl"
    write_stl_binary(p, tris)
    return [p]


def gen_m2() -> list[Path]:
    tris = torus(big_r=60, small_r=20, u=700, v=350)
    p = CASES / "models/M2/M2_medium.stl"
    write_stl_binary(p, tris)
    return [p]


def gen_m3() -> list[Path]:
    tris = uv_sphere(radius=80, segments=1000, rings=500)   # 1,000,000 面（规格 100–300万面）
    p = CASES / "models/M3/M3_big.3mf"
    write_3mf(p, [(tris, (0.0, 0.0, 0.0), "M3_big")])
    return [p]


def gen_m4() -> list[Path]:
    tris = uv_sphere(radius=100, segments=2236, rings=1118)  # ≈5M 面（规格 300–1000万）
    p = CASES / "models/M4/M4_highfaces.obj"
    write_obj(p, tris, "M4_highfaces")
    return [p]


def gen_m5() -> list[Path]:
    """薄壁开口盒阵列 + 悬挑横梁（薄壁/悬垂/细边——切片支撑敏感路径）。"""
    tris: list[Tri] = []
    for gx in range(3):
        for gy in range(3):
            cx, cy = gx * 42 - 42, gy * 42 - 42
            tris += open_thin_box(w=36, d=36, h=40, wall=0.9, cx=cx, cy=cy)
            tris += box(sx=2.0, sy=30, sz=2.0, cx=cx, cy=cy, cz=42)      # 悬挑横梁
            tris += box(sx=30, sy=2.0, sz=2.0, cx=cx, cy=cy, cz=42)
    p = CASES / "models/M5/M5_complex.stl"
    write_stl_binary(p, tris)
    return [p]


def gen_m6_components() -> list[Path]:
    """多盘样本的正本需 Orca 一次性组装（盘归属是 Orca 私有元数据），
    这里生成 10 组盘源组件 + 组装说明，组装后冻结为只读样本。"""
    outs = []
    part = cylinder(radius=15, height=20, segments=48)
    for plate in range(1, 11):
        # 每盘 4 个对象，位置区分盘号（组装时逐盘放入）
        objs = []
        for k in range(4):
            dx = (k % 2) * 40.0
            dy = (k // 2) * 40.0
            objs.append((translated(part, dx, dy, 0.0),
                         (dx, dy, 0.0), f"plate{plate}_obj{k+1}"))
        p = CASES / f"projects/M6_src/plate{plate:02d}.3mf"
        write_3mf(p, objs)
        outs.append(p)
    note = CASES / "projects/M6_assembly_note.md"
    note.write_text(
        "# M6 多盘工程组装说明（一次性人工步骤）\n\n"
        "盘归属是 Orca 私有元数据，脚本无法凭空生成多盘 3MF。步骤：\n"
        "1. 打开 Orca，用 Ctrl+I 依次导入本目录 M6_src/plate01..10.3mf；\n"
        "2. 每盘一组对象：全选该组 → 对象列表右键「移动到新盘」（或快捷键）建立盘号；\n"
        "3. 保留 1–2 个空盘（规格要求含空盘）；\n"
        "4. 另存为 cases/projects/M6_multiplate.3mf（冻结只读）；\n"
        "5. 在 config/samples.yaml 登记 sha256/faces，并补 main_plate（主测非空盘）\n"
        "   与 expected_objects（该盘预期对象数）。\n", encoding="utf-8")
    outs.append(note)
    return outs


def gen_m7() -> list[Path]:
    """满盘：49 个 20mm 件按 34mm 间距网格铺满 U1 床面（276×293，居中）。"""
    part = cylinder(radius=9.5, height=30, segments=512)
    cols, rows, pitch = 7, 7, 34.0
    span_x = (cols - 1) * pitch
    span_y = (rows - 1) * pitch
    objs = []
    n = 0
    for gy in range(rows):
        for gx in range(cols):
            n += 1
            dx = -span_x / 2 + gx * pitch
            dy = -span_y / 2 + gy * pitch
            objs.append((translated(part, dx, dy, 0.0), (dx, dy, 0.0), f"part{n:02d}"))
    p = CASES / "projects/M7_fullplate.3mf"
    write_3mf(p, objs)
    return [p]


def gen_m8_note() -> list[Path]:
    note = CASES / "models/M8/README.md"
    note.write_text(
        "# M8 STEP 源文件（B-rep 装配）\n\n"
        "STEP 承载精确 B-rep 几何，无法由网格脚本合成（需要 CAD 内核）。采集方式：\n"
        "1. 从 CAD（SolidWorks/Fusion/Creo）导出一个几十个零件的中等复杂度装配体，\n"
        "   含孔/圆角/曲面特征（纯方块装配体细分压力不足）；\n"
        "2. 放到本目录命名 M8_assembly.step；\n"
        "3. 在 Orca 导入确认可打开，记录导入时的曲面细分偏差设置；\n"
        "4. 在 config/samples.yaml 登记 sha256 与 tessellation_deviation。\n", encoding="utf-8")
    return [note]


# ---------------------------------------------------------------------------
# 登记表回填（samples.yaml 保持人工可读；按样本节做定向正则替换）

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _count_faces(path: Path) -> int:
    name = path.name.lower()
    if name.endswith(".stl"):
        data = path.read_bytes()
        n = struct.unpack("<I", data[80:84])[0]
        return n
    if name.endswith(".3mf"):
        with zipfile.ZipFile(path) as z:
            model = next(nm for nm in z.namelist() if nm.endswith(".model"))
            xml = z.read(model).decode("utf-8", errors="replace")
            # 逐对象面数 × build item 引用次数（实例化满盘：同 mesh 多 item）
            total = 0
            for chunk in xml.split("<object ")[1:]:
                tris = chunk.count("<triangle ")
                obj_id = re.search(r'id="(\d+)"', chunk)
                if not obj_id:
                    continue
                refs = len(re.findall(rf'<item objectid="{obj_id.group(1)}"', xml))
                total += tris * max(1, refs)
            return total
    if name.endswith(".obj"):
        return path.read_bytes().count(b"\nf ") + path.read_bytes().count(b"f ")
    if name.endswith(".step") or name.endswith(".stp"):
        return 0     # STEP 曲面数需 CAD 内核统计；导入后按细分结果登记
    return 0


def update_registry(entries: dict[str, dict]) -> None:
    """把 {Mx: {path, sha256, faces}} 定向写回 samples.yaml（保留注释结构）。"""
    text = SAMPLES_YAML.read_text(encoding="utf-8")
    for sid, info in entries.items():
        rel = str(info["path"].relative_to(PROJECT_ROOT)).replace("\\", "/")
        sha, faces = info["sha256"], info["faces"]
        # 单行式样本（M1-M5,M7,M9）：path: "..."/null, sha256: null, faces: null
        pat = re.compile(rf'(\n  {sid}: \{{[^\n]*?”)'.replace("”", ""), re.S)  # noqa: 占位防空
        line_pat = re.compile(rf'(\n  {sid}: \{{[^\n]*?\}})')
        m = line_pat.search(text)
        if m:
            line = m.group(1)
            line = re.sub(r'path: (?:"[^"]*"|null)', f'path: "{rel}"', line)
            line = re.sub(r'sha256: (?:"[^"]*"|null)', f'sha256: "{sha}"', line)
            line = re.sub(r'faces: (?:\d+|null)', f'faces: {faces}', line)
            text = text[:m.start(1)] + line + text[m.end(1):]
            continue
        # 多行式样本（M6/M8）：在节内替换三个字段
        sec_pat = re.compile(rf'(\n  {sid}:\n(?:    [^\n]*\n)+)')
        ms = sec_pat.search(text)
        if ms:
            sec = ms.group(1)
            sec = re.sub(r'path: (?:"[^"]*"|null)', f'path: "{rel}"', sec)
            sec = re.sub(r'sha256: (?:"[^"]*"|null)', f'sha256: "{sha}"', sec)
            if "faces:" in sec:
                sec = re.sub(r'faces: (?:\d+|null)', f'faces: {faces}', sec)
            text = text[:ms.start(1)] + sec + text[ms.end(1):]
    SAMPLES_YAML.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--with-m4", action="store_true")
    ap.add_argument("--no-register", action="store_true", help="（默认）不回填登记表")
    ap.add_argument("--register", action="store_true", help="回填登记表（会覆盖 M1–M7 条目，模型仓库布局下勿用）")
    args = ap.parse_args(argv)

    tasks = {
        "M1": gen_m1, "M2": gen_m2, "M3": gen_m3,
        "M5": gen_m5, "M6": gen_m6_components, "M7": gen_m7, "M8": gen_m8_note,
    }
    # M6 生成的是盘源组件（正本需 Orca 一次性组装），不参与主样本登记
    NON_REGISTRY = {"M6"}
    if args.with_m4:
        tasks["M4"] = gen_m4
    selected = args.only or [k for k in tasks if k != "M4"]

    entries: dict[str, dict] = {}
    for sid in selected:
        fn = tasks.get(sid)
        if not fn:
            print(f"跳过 {sid}（无自动生成器）")
            continue
        print(f"[{sid}] 生成中…", flush=True)
        outs = fn()
        for p in outs:
            if p.suffix.lower() in (".stl", ".obj", ".3mf"):
                faces = _count_faces(p)
                sha = _sha256(p)
                size_mb = p.stat().st_size / 1024 / 1024
                print(f"  {p.relative_to(PROJECT_ROOT)}  {size_mb:.1f}MB  {faces:,} 面  sha256={sha[:16]}…")
                if sid not in NON_REGISTRY:
                    entries[sid] = {"path": p, "sha256": sha, "faces": faces}
            else:
                print(f"  {p.relative_to(PROJECT_ROOT)}（说明/组件，不登记）")

    if entries and args.register and not args.no_register:
        update_registry(entries)
        print(f"\n已回填登记表 config/samples.yaml：{sorted(entries)}")
    if not entries:
        print("\n本次无样本文件产出（M6/M8 为组件与说明）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
