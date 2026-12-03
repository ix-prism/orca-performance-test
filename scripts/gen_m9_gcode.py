# -*- coding: utf-8 -*-
"""M9（>100MB 大 G-code）生成：用被测包命令行切 M4（GC002）单盘，xz 压缩后放进模型仓库 derived/。

M9 用于 G-code 查看器加载 / 滚动类测试，它本身是**输入样本**，必须冻结（跨版本复用同一份文件），
所以由某个正式版切一次、压缩入库（普通 git，不占 LFS），并记录来源；性能测试用到时自动解压到缓存
（core/samples.py：_materialize_xz）。只依赖标准库，可直接拷到测试机运行。

用法：
  python gen_m9_gcode.py --exe <release>/snapmaker-orca.exe --model <models>/real/GC002.3mf --out-dir <models>/derived
输出：derived/M9_GC002_plate1.gcode.xz；打印解压后 sha256（登记到 samples.yaml 的 sha256）、压缩包 sha256、大小。
"""
from __future__ import annotations

import argparse
import hashlib
import lzma
import shutil
import subprocess
import tempfile
import time
from pathlib import Path


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(1 << 22):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", required=True)
    ap.add_argument("--model", required=True, help="M4 源工程（real/GC002.3mf）")
    ap.add_argument("--out-dir", required=True, help="模型仓库 derived/ 目录")
    ap.add_argument("--min-mb", type=float, default=100.0)
    ap.add_argument("--timeout", type=int, default=1800)
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="m9_"))
    datadir, outdir = work / "datadir", work / "out"
    datadir.mkdir(); outdir.mkdir()
    cmd = [args.exe, "--datadir", str(datadir), "--allow-newer-file", "--slice", "1",
           "--outputdir", str(outdir), str(Path(args.model).resolve())]
    t0 = time.perf_counter()
    rc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=args.timeout).returncode
    gcodes = sorted(outdir.glob("*.gcode"), key=lambda p: p.stat().st_size, reverse=True)
    print(f"slice rc={rc} {time.perf_counter() - t0:.1f}s outputs={[g.name for g in gcodes]}")
    if not gcodes:
        raise SystemExit("没有生成 .gcode")
    g = gcodes[0]
    mb = g.stat().st_size / 1048576
    if mb < args.min_mb:
        raise SystemExit(f"G-code 只有 {mb:.1f} MB，小于 {args.min_mb} MB，不满足 M9 定义")
    raw_sha = sha256(g)
    out = Path(args.out_dir) / f"M9_{Path(args.model).stem}_plate1.gcode.xz"
    out.parent.mkdir(parents=True, exist_ok=True)
    t1 = time.perf_counter()
    with open(g, "rb") as fin, lzma.open(out, "wb", preset=9) as fout:
        shutil.copyfileobj(fin, fout, 1 << 22)
    print(f"gcode: {g.name} {mb:.1f} MB sha256={raw_sha}")
    print(f"xz: {out} {out.stat().st_size / 1048576:.1f} MB packed_sha256={sha256(out)} ({time.perf_counter() - t1:.0f}s)")
    print(f"exe sha256={sha256(Path(args.exe))}")
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
