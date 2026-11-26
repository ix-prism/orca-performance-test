# -*- coding: utf-8 -*-
"""打印机切换探测 —— Bambu 项目打开后把打印机切到 Snapmaker U1。

背景：准备页左侧的打印机/工艺下拉不是标准 ComboBox（UIA 只暴露容器），
录屏显示需手动下拉选 Snapmaker U1。本脚本：
1. 打开项目并自动确认两个弹窗（复用 driver._handle_project_dialogs）；
2. dump 含 Bambu/打印机文本的控件（任意 class）；
3. 点击打印机下拉 → dump 弹出层 → 用 OCR 找「Snapmaker U1」并点击；
4. 验证左侧面板出现 Snapmaker U1 与工艺变化。

用法：
  python scripts/probe_printer_switch.py <3mf路径>
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp
from orca_perf.driver import ocr

MODEL = Path(sys.argv[1]).resolve()


def hits(main_w, keys: tuple[str, ...], limit: int = 25):
    rows = []
    for c in main_w.descendants():
        try:
            txt = (c.window_text() or "").replace("\n", " ")[:70]
            if txt and any(k in txt for k in keys):
                r = c.rectangle()
                rows.append((c.friendly_class_name(), c.class_name(), txt,
                             f"{r.left},{r.top},{r.right},{r.bottom}"))
        except Exception:
            continue
        if len(rows) >= limit:
            break
    return rows


def main() -> int:
    s = get_settings()
    print(f"launch ... {MODEL.name}")
    lr = dapp.launch(s.exe_path, s.process_names)
    pid = lr.pid
    import pywinauto.keyboard as kb
    try:
        conn = dapp._connect(pid)
        main_w = dapp._focus_main(conn)
        time.sleep(0.3)
        kb.send_keys("^o")
        dlg = dapp._dialog_by_title(conn, "选择一个文件", timeout_s=8)
        edits = [c for c in dlg.descendants()
                 if c.friendly_class_name() == "Edit"
                 and (c.rectangle().right - c.rectangle().left) > 500]
        max(edits, key=lambda c: c.rectangle().right - c.rectangle().left) \
            .set_edit_text(str(MODEL))
        next(c for c in dlg.descendants()
             if c.friendly_class_name() == "Button"
             and "打开" in (c.window_text() or "")).click_input()

        handled: list[str] = []
        t0 = time.perf_counter()
        stem = MODEL.stem[:6]
        deadline = time.perf_counter() + 40
        while time.perf_counter() < deadline:
            dapp._handle_project_dialogs(conn, handled)
            try:
                if stem in dapp._main_window_title(conn):
                    break
            except Exception:
                pass
            time.sleep(0.3)
        print(f"[{time.perf_counter()-t0:5.2f}] 弹窗={handled} 标题={dapp._main_window_title(conn)!r}")
        time.sleep(2.0)

        print("=== 含 Bambu 的控件 ===")
        for r in hits(main_w, ("Bambu",), 15):
            print("   ", r)

        # 点打印机下拉：按「Bambu…nozzle(」精确识别（自绘 wxWindowNR 控件）
        cands = [c for c in main_w.descendants()
                 if c.class_name() == "wxWindowNR"
                 and "nozzle(" in (c.window_text() or "")
                 and (c.window_text() or "").startswith(("Bambu", "Snapmaker"))
                 and len(c.window_text() or "") < 120]
        if not cands:
            print("!! 未找到打印机下拉控件")
            return 1
        target = cands[0]
        r = target.rectangle()
        print(f"点击打印机控件: {target.window_text()!r} rect={r.left},{r.top},{r.right},{r.bottom}")
        target.click_input()
        time.sleep(1.0)

        # dump 所有可见窗口（弹出层可能是独立窗口或主窗子控件）
        print("=== 点击后可见窗口 ===")
        try:
            for w in conn.windows():
                try:
                    if w.is_visible():
                        print(f"   win {w.window_text()!r} class={w.class_name()}")
                except Exception:
                    continue
        except Exception:
            pass
        print("=== 主窗内出现 Snapmaker U1 的控件 ===")
        for r2 in hits(main_w, ("Snapmaker U1",), 10):
            print("   ", r2)

        # 下拉层是自绘 panel（UIA 无内容）：截图 + OCR 找 Snapmaker U1 并点击
        panel = next((w for w in conn.windows()
                      if (w.window_text() or "") == "panel" and w.is_visible()), None)
        if panel is None:
            print("!! 未找到下拉 panel")
            return 1
        pr = panel.rectangle()
        print(f"panel rect={pr.left},{pr.top},{pr.right},{pr.bottom}")
        img = ocr.grab({"left": pr.left, "top": pr.top,
                        "width": pr.right - pr.left, "height": pr.bottom - pr.top})
        texts = ocr.get_engine().recognize(img)
        print("=== 下拉层 OCR 文本 ===")
        for t, box in texts:
            print(f"    {box} {t!r}")
        hit = next(((t, box) for t, box in texts
                    if "snapmakeru1" in t.replace(" ", "").lower()), None)
        if hit is None:
            print("!! OCR 未找到 Snapmaker U1")
            return 1
        t, (l, top, r2, b) = hit
        cx, cy = pr.left + (l + r2) // 2, pr.top + (top + b) // 2
        print(f"点击下拉项 {t!r} at ({cx},{cy})")
        import pywinauto.mouse as mouse
        mouse.click(button="left", coords=(cx, cy))
        time.sleep(2.5)
        print("=== 切换后：含 Snapmaker / 0.20mm 的控件 ===")
        for r3 in hits(main_w, ("Snapmaker", "0.20mm"), 12):
            print("   ", r3)
        print(f"=== 结果 标题={dapp._main_window_title(conn)!r}")
    finally:
        try:
            dapp.quit_orca(pid, graceful_s=20)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
