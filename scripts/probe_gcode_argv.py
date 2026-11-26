# -*- coding: utf-8 -*-
"""gcode 带文件启动探测 —— Windows 版是否加载命令行传入的 .gcode。

源码线索：GUI_Init.cpp 的 _WIN32 分支在 wxEntry 前把 argc 改为 1（丢弃参数），
文件参数依赖单实例 IPC 转发或 init_params；本脚本直接实测行为。
同时验证 README 中 S1「带文件启动」是否真实可用。

用法：
  python scripts/probe_gcode_argv.py [gcode路径]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp

GCODE = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
    "data/cache/products/M1_cube_wirecheck_205120_e89415.gcode")


def main() -> int:
    s = get_settings()
    print(f"launch with arg: {GCODE.resolve()}  size={GCODE.stat().st_size/1024/1024:.1f}MB")
    t0 = time.perf_counter()
    lr = dapp.launch(s.exe_path, s.process_names, args=[str(GCODE.resolve())])
    pid = lr.pid
    try:
        conn = dapp._connect(pid)
        seen: dict[str, float] = {}
        t_title = None
        stem = GCODE.stem
        deadline = time.perf_counter() + 60
        while time.perf_counter() < deadline:
            dt = time.perf_counter() - t0
            try:
                for w in conn.windows():
                    try:
                        t = w.window_text() or ""
                        if t and w.is_visible() and t not in seen:
                            seen[t] = dt
                            print(f"[{dt:6.2f}] +窗口 {t!r}")
                        if t_title is None and stem in t:
                            t_title = dt
                            print(f"[{dt:6.2f}] 标题为文件名（gcode 已加载）")
                    except Exception:
                        continue
            except Exception:
                pass
            if t_title is not None:
                break
            time.sleep(0.3)
        # 预览页信号：OCR 等「走线类型」
        from orca_perf.driver import ocr
        t_ocr = None
        try:
            res = ocr.wait_appear(["走线类型"], timeout_s=30, poll_s=0.25)
            t_ocr = res.t_detected - t0
            print(f"[{t_ocr:6.2f}] OCR『走线类型』出现")
        except Exception as e:
            print(f"OCR『走线类型』未出现: {str(e)[:80]}")
        print(f"=== 主窗可见 {None if lr.t_visible is None else round(lr.t_visible-t0,2)}s  "
              f"标题/文件名 {None if t_title is None else round(t_title,2)}s  "
              f"预览面板 {None if t_ocr is None else round(t_ocr,2)}s")
    finally:
        try:
            dapp.quit_orca(pid, graceful_s=30)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
