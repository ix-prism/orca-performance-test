# -*- coding: utf-8 -*-
"""G-code 打开行为探测 —— Orca 对 .gcode 的支持边界与终点信号（一次性工具）。

Orca 源码结论：
- Ctrl+I（模型导入）文件过滤器 FT_MODEL 不含 .gcode；
- 「打开」(Ctrl+O) 按扩展名分发，.gcode → Plater::load_gcode（新建项目→切预览页
  →GCodeProcessor 解析），属预览查看器而非模型加载。
本脚本实测：对话框能否接受 .gcode、打开后标题/窗口/OCR 信号、耗时量级。

用法：
  python scripts/probe_gcode_open.py [gcode路径]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp

GCODE = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
    "data/cache/products/M1_cube_wirecheck_205120_e89415.gcode")


def has_title(conn, keyword: str) -> bool:
    try:
        for w in conn.windows():
            try:
                if keyword in (w.window_text() or "") and w.is_visible():
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def main() -> int:
    s = get_settings()
    print(f"launch ... gcode={GCODE}")
    lr = dapp.launch(s.exe_path, s.process_names)
    pid = lr.pid
    import pywinauto.keyboard as kb
    try:
        conn = dapp._connect(pid)
        main_w = dapp._focus_main(conn)
        time.sleep(0.3)
        kb.send_keys("^o")
        dlg = dapp._dialog_by_title(conn, "选择一个文件", timeout_s=8)
        if dlg is None:
            print("open 对话框未出现")
            return 1
        print("对话框过滤器:", [c.window_text() for c in dlg.descendants()
                             if c.friendly_class_name() == "ComboBox"][:3])
        edits = [c for c in dlg.descendants()
                 if c.friendly_class_name() == "Edit"
                 and (c.rectangle().right - c.rectangle().left) > 500]
        if not edits:
            print("找不到文件名输入框")
            return 1
        max(edits, key=lambda c: c.rectangle().right - c.rectangle().left) \
            .set_edit_text(str(GCODE.resolve()))
        ok_btn = next((c for c in dlg.descendants()
                       if c.friendly_class_name() == "Button"
                       and "打开" in (c.window_text() or "")), None)
        if ok_btn is None:
            print("找不到打开按钮")
            return 1
        t0 = time.perf_counter()
        ok_btn.click_input()
        print(f"[{0.0:6.2f}] 点击打开")
        seen: dict[str, float] = {}
        gone: dict[str, float] = {}
        for _ in range(100):                      # 最长 30s
            dt = time.perf_counter() - t0
            wins = []
            try:
                wins = [(w.window_text() or "", w.class_name())
                        for w in conn.windows() if w.is_visible()]
            except Exception:
                pass
            for t, cls in wins:
                if t and t not in seen:
                    seen[t] = dt
                    print(f"[{dt:6.2f}] +窗口 {t!r} class={cls}")
            if "载入中..." in seen and "载入中..." not in gone \
                    and not has_title(conn, "载入中"):
                gone["载入中..."] = dt
                print(f"[{dt:6.2f}] 进度窗消失")
            title = main_w.window_text()
            if dt > 0.5 and title != "未命名 - Snapmaker Orca":
                print(f"[{dt:6.2f}] 主窗标题 -> {title!r}")
                break
            time.sleep(0.3)
        # 预览页信号：走线类型/层滑块文本
        try:
            texts = [c.window_text() or "" for c in main_w.descendants()]
            keys = [t for t in texts if any(k in t for k in
                    ("走线类型", "层", "G-code", "温度", "速度"))]
            print(f"预览页候选文本（前 12）: {keys[:12]}")
        except Exception:
            pass
        print(f"=== 耗时 {time.perf_counter() - t0:.2f}s  标题={main_w.window_text()!r}")
    finally:
        try:
            dapp.quit_orca(pid, graceful_s=30)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
