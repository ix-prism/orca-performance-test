# -*- coding: utf-8 -*-
"""M8 STEP 样本生成器 —— 方案 4.1「中等复杂度 B-rep 装配」，参数固定可复现。

用 gmsh 的 OpenCASCADE 内核建 14 个 B-rep 实体（平面/圆柱/球/锥面），
导出 AP214 STEP（compound of solids）。Orca 导入时会按 linear/angle 偏差
三角化（默认 0.003mm / 0.5rad），偏差设置登记在 config/samples.yaml。

布局（z 自下而上）：
  底板 160×100×6（4 角孔 φ5 + 中央 φ40 + 8 减重孔 φ8）
  中央圆盘 φ90×8（6×φ10 孔）  z=6..14
  四角立柱 φ12×40（66,±36）    z=6..46
  顶板 160×100×5（中央 φ60 + 4 立柱孔）z=46..51
  两侧 L 形托架（8×8×30 竖板 + 26×8×6 横板）
  球座 φ20 与锥台 φ12/φ6 置于顶板上方（互不重叠）

用法：
  python scripts/gen_step_m8.py            # 生成并打印 sha256/尺寸/实体数
  python scripts/gen_step_m8.py --register # 追加回填 config/samples.yaml（sha256）

依赖：pip install gmsh（OCC 内核随 wheel 提供，无需 FreeCAD）
"""
from __future__ import annotations

import argparse
import hashlib
import math
import re
from pathlib import Path

import gmsh

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUT = PROJECT_ROOT / "cases" / "models" / "M8" / "M8_assembly.step"
SAMPLES_YAML = PROJECT_ROOT / "config" / "samples.yaml"


def build() -> list[tuple[int, int]]:
    """构建装配并返回实体列表（参数全部固定，重跑结果一致）。"""
    occ = gmsh.model.occ
    solids: list[tuple[int, int]] = []

    # 1) 底板 160×100×6：4 角孔 φ5 + 中央 φ40 + 8 减重孔 φ8
    plate = occ.addBox(-80, -50, 0, 160, 100, 6)
    holes = [occ.addCylinder(x, y, -2, 0, 0, 10, 2.5)
             for x in (-70, 70) for y in (-40, 40)]
    holes.append(occ.addCylinder(0, 0, -2, 0, 0, 10, 20))
    holes += [occ.addCylinder(x, y, -2, 0, 0, 10, 4)
              for x in (-50, -25, 25, 50) for y in (-20, 20)]
    plate = occ.cut([(3, plate)], [(3, h) for h in holes])[0][0][1]
    solids.append((3, plate))

    # 2) 中央圆盘 φ90×8（z=6）：6×φ10 孔
    disc = occ.addCylinder(0, 0, 6, 0, 0, 8, 45)
    dh = [occ.addCylinder(28 * math.cos(math.pi / 3 * i),
                          28 * math.sin(math.pi / 3 * i), 4, 0, 0, 12, 5)
          for i in range(6)]
    disc = occ.cut([(3, disc)], [(3, h) for h in dh])[0][0][1]
    solids.append((3, disc))

    # 3) 四角立柱 φ12×40（z=6..46）
    solids += [(3, occ.addCylinder(x, y, 6, 0, 0, 40, 6))
               for x in (-66, 66) for y in (-36, 36)]

    # 4) 顶板 160×100×5（z=46）：中央 φ60 开口 + 4 立柱孔 φ12.4
    top = occ.addBox(-80, -50, 46, 160, 100, 5)
    th = [occ.addCylinder(0, 0, 44, 0, 0, 10, 30)]
    th += [occ.addCylinder(x, y, 44, 0, 0, 10, 6.2)
           for x in (-66, 66) for y in (-36, 36)]
    top = occ.cut([(3, top)], [(3, h) for h in th])[0][0][1]
    solids.append((3, top))

    # 5) 两侧 L 形托架：竖板 8×8×30 + 横板 26×8×6（fuse 成单实体）
    for sx in (-1, 1):
        vx = 60 if sx > 0 else -68          # 竖板 x 起点
        hx = 34 if sx > 0 else -60          # 横板 x 起点
        v = occ.addBox(vx, 42, 6, 8, 8, 30)
        h = occ.addBox(hx, 42, 6, 26, 8, 6)
        solids.append((3, occ.fuse([(3, v)], [(3, h)])[0][0][1]))

    # 6) 球座（球面）与锥台（圆锥面），置于顶板上方互不重叠
    solids.append((3, occ.addSphere(0, 30, 61, 10)))
    solids.append((3, occ.addCone(-30, 30, 51, 0, 0, 8, 6, 3)))

    occ.synchronize()
    return solids


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--register", action="store_true", help="回填 samples.yaml 的 sha256")
    args = ap.parse_args()

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("M8_assembly")
        solids = build()
        OUT.parent.mkdir(parents=True, exist_ok=True)
        gmsh.write(str(OUT))
    finally:
        gmsh.finalize()

    # STEP 头 FILE_NAME 带生成时刻：固定为常量，保证重跑 sha256 一致（样本可复现）
    raw = OUT.read_bytes()
    raw = re.sub(rb"(FILE_NAME\('[^']*',')\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(')", rb"\g<1>2026-01-01T00:00:00\g<2>", raw, count=1)
    OUT.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    size_mb = OUT.stat().st_size / 1024 / 1024
    print(f"out: {OUT}")
    print(f"solids: {len(solids)}  size: {size_mb:.2f}MB  sha256: {sha}")

    if args.register:
        text = SAMPLES_YAML.read_text(encoding="utf-8")
        text = re.sub(r"(M8:\n(?:.*\n)*?\s+sha256:\s*)(null|\"[0-9a-f]{64}\")",
                      lambda m: m.group(1) + f'"{sha}"', text, count=1)
        SAMPLES_YAML.write_text(text, encoding="utf-8")
        print("samples.yaml: M8.sha256 已回填")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
