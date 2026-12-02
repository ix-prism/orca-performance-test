# -*- coding: utf-8 -*-
"""Orca「添加基本体」同款几何（方块 / 圆柱 / 球体 / 圆环）→ 二进制 STL。

完全按 OrcaSlicer 源码复刻，便于在发布包上测"最简单模型"的加载 / 切片 / 导出基线：
- 尺寸：GUI_ObjectList.cpp create_mesh()，side = 0.1 × max(打印区域宽, 深)
  （GLCanvas3D::get_size_proportional_to_max_bed_size(0.1)）。Snapmaker U1 打印区域
  0.5..270.5 × 1..271 → 270 × 270 → side = 27 mm。
    Cube     its_make_cube(side, side, side)
    Cylinder its_make_cylinder(0.5*side, side)            fa 默认 2π/180（180 段）
    Sphere   its_make_sphere(0.5*side, π/90)              180 扇区 × 90 层
    Torus    its_make_torus(0.5*side, 0.125*side, π/60)   120 × 120
- 网格：libslic3r/TriangleMesh.cpp 的 its_make_* 同算法、同顶点/面片顺序，float32 坐标。

用法：
  python scripts/gen_primitives.py                                # 写到 ../3mf-test-models/generated/primitives
  python scripts/gen_primitives.py --out-dir <dir> --bed 270 270  # 其他机型（side=0.1×max）
输出确定（固定 STL 头），重跑 sha256 一致。
"""
from __future__ import annotations

import argparse
import hashlib
import math
import struct
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
f32 = np.float32


def _rot2(angle: float, x: float, y: float) -> tuple[float, float]:
    """Eigen::Rotation2Df(angle) * (x, y)，按 float 精度计算。"""
    a = f32(angle)
    c, s = f32(math.cos(a)), f32(math.sin(a))
    return float(f32(c * f32(x) - s * f32(y))), float(f32(s * f32(x) + c * f32(y)))


def make_cube(x: float, y: float, z: float):
    x, y, z = float(f32(x)), float(f32(y)), float(f32(z))
    faces = [(0, 1, 2), (0, 2, 3), (4, 5, 6), (4, 6, 7), (0, 4, 7), (0, 7, 1), (1, 7, 6), (1, 6, 2),
             (2, 6, 5), (2, 5, 3), (4, 0, 3), (4, 3, 5)]
    verts = [(x, y, 0), (x, 0, 0), (0, 0, 0), (0, y, 0), (x, y, z), (0, y, z), (0, 0, z), (x, 0, z)]
    return verts, faces


def make_cylinder(r: float, h: float, fa: float = 2 * math.pi / 180):
    n_steps = math.ceil(2.0 * math.pi / fa)
    angle_step = 2.0 * math.pi / n_steps
    hf = float(f32(h))
    verts = [(0.0, 0.0, 0.0), (0.0, 0.0, hf)]
    faces = []
    px, py = _rot2(0.0, 0.0, r)
    verts += [(px, py, 0.0), (px, py, hf)]
    for i in range(1, n_steps):
        px, py = _rot2(angle_step * i, 0.0, float(f32(r)))
        verts += [(px, py, 0.0), (px, py, hf)]
        vid = len(verts) - 1
        faces += [(0, vid - 1, vid - 3), (vid, 1, vid - 2), (vid, vid - 2, vid - 3), (vid, vid - 3, vid - 1)]
    vid = len(verts) - 1
    faces += [(0, 2, vid - 1), (3, 1, vid), (vid, 2, 3), (vid, vid - 1, 2)]
    return verts, faces


def make_sphere(radius: float, fa: float):
    sector_count = int(math.ceil(2.0 * math.pi / fa))
    stack_count = int(math.ceil(math.pi / fa))
    sector_step = float(f32(2.0 * math.pi / sector_count))
    stack_step = float(f32(math.pi / stack_count))
    verts = []
    for i in range(stack_count + 1):
        stack_angle = 0.5 * math.pi - stack_step * i
        xy = radius * math.cos(stack_angle)
        z = radius * math.sin(stack_angle)
        if i == 0 or i == stack_count:
            verts.append((float(f32(xy)), 0.0, float(f32(z))))
        else:
            for j in range(sector_count):
                sa = sector_step * j
                verts.append((float(f32(xy * math.cos(sa))), float(f32(xy * math.sin(sa))), float(f32(z))))
    faces = []
    for i in range(stack_count):
        k1 = 0 if i == 0 else 1 + (i - 1) * sector_count
        k1_first = k1
        k2 = 1 if i == 0 else k1 + sector_count
        k2_first = k2
        for j in range(sector_count):
            k1_next, k2_next = k1, k2
            if i != 0:
                k1_next = k1_first if j + 1 == sector_count else k1 + 1
                faces.append((k1, k2, k1_next))
            if i + 1 != stack_count:
                k2_next = k2_first if j + 1 == sector_count else k2 + 1
                faces.append((k1_next, k2, k2_next))
            k1, k2 = k1_next, k2_next
    return verts, faces


def make_torus(r: float, h: float, fa: float):
    n_major = math.ceil(2.0 * math.pi / fa)
    n_minor = math.ceil(2.0 * math.pi / fa)
    major_step = 2.0 * math.pi / n_major
    minor_step = 2.0 * math.pi / n_minor
    verts = []
    for i in range(n_major):
        cm, sm = math.cos(i * major_step), math.sin(i * major_step)
        for j in range(n_minor):
            cn, sn = math.cos(j * minor_step), math.sin(j * minor_step)
            verts.append((float(f32((r + h * cn) * cm)), float(f32((r + h * cn) * sm)), float(f32(h * sn))))
    faces = []
    for i in range(n_major):
        inext = (i + 1) % n_major
        for j in range(n_minor):
            jnext = (j + 1) % n_minor
            v0, v1 = i * n_minor + j, inext * n_minor + j
            v2, v3 = inext * n_minor + jnext, i * n_minor + jnext
            faces += [(v0, v1, v2), (v0, v2, v3)]
    return verts, faces


def write_stl(path: Path, verts, faces, name: str) -> str:
    v = np.asarray(verts, dtype=np.float32)
    f = np.asarray(faces, dtype=np.int64)
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    n = np.cross(b - a, c - a).astype(np.float32)
    ln = np.linalg.norm(n, axis=1).astype(np.float32)
    ln[ln == 0] = 1
    n = (n / ln[:, None]).astype(np.float32)
    rec = np.zeros(len(f), dtype=[("n", "<f4", 3), ("a", "<f4", 3), ("b", "<f4", 3), ("c", "<f4", 3), ("attr", "<u2")])
    rec["n"], rec["a"], rec["b"], rec["c"] = n, a, b, c
    header = f"Orca primitive {name}".encode("ascii").ljust(80, b" ")[:80]
    path.parent.mkdir(parents=True, exist_ok=True)
    data = header + struct.pack("<I", len(f)) + rec.tobytes()
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str((PROJECT_ROOT.parent / "3mf-test-models" / "generated" / "primitives")))
    ap.add_argument("--bed", nargs=2, type=float, default=[270.0, 270.0], metavar=("W", "D"),
                    help="打印区域宽 深（mm），Snapmaker U1 为 270 270")
    args = ap.parse_args(argv)
    side = 0.1 * max(args.bed)
    out = Path(args.out_dir)
    shapes = {
        "cube": make_cube(side, side, side),
        "cylinder": make_cylinder(0.5 * side, side),
        "sphere": make_sphere(0.5 * side, math.pi / 90),
        "torus": make_torus(0.5 * side, 0.125 * side, math.pi / 60),
    }
    tag = f"{side:g}mm".replace(".", "p")
    for name, (verts, faces) in shapes.items():
        p = out / f"{name}_{tag}.stl"
        sha = write_stl(p, verts, faces, f"{name} side={side:g}mm")
        print(f"{p.name:24s} faces={len(faces):6d} verts={len(verts):6d} sha256={sha[:16]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
