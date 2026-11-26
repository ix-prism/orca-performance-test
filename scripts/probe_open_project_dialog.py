# -*- coding: utf-8 -*-
"""打开工程弹窗探测 —— 标定项目配置不匹配/数值替换类对话框。

用途：Bambu 项目在 Snapmaker Orca 打开时会弹"配置/数值替换"式对话框，
阻塞 load_model（它只等进度窗与标题）。本脚本逐 0.5s 枚举窗口，
命中新对话框即 dump 标题/文本/按钮，然后点「取消」或 ESC 收尾。

用法：
  python scripts/probe_open_project_dialog.py <3mf路径>
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp

MODEL = Path(sys.argv[1]).resolve()
KEYS = ("替换", "数值", "配置", "警告", "提示", "确认", "继续", "信息",
        "Cancel", "Replace")


def dump(dlg) -> list[tuple[str, str, str]]:
    rows = []
    for c in dlg.descendants():
        try:
            txt = (c.window_text() or "").replace("\n", " ")[:100]
            if txt:
                rows.append((c.friendly_class_name(), c.class_name(), txt))
        except Exception:
            continue
    return rows


def main() -> int:
    s = get_settings()
    print(f"launch ... model={MODEL.name}")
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
        edits = [c for c in dlg.descendants()
                 if c.friendly_class_name() == "Edit"
                 and (c.rectangle().right - c.rectangle().left) > 500]
        max(edits, key=lambda c: c.rectangle().right - c.rectangle().left) \
            .set_edit_text(str(MODEL))
        next(c for c in dlg.descendants()
             if c.friendly_class_name() == "Button"
             and "打开" in (c.window_text() or "")).click_input()
        t0 = time.perf_counter()
        print(f"[{0.00:5.2f}] 已点打开，开始 enumeration")

        seen: set[str] = set()
        found = None
        for _ in range(120):                  # 60s
            dt = time.perf_counter() - t0
            try:
                for w in conn.windows():
                    try:
                        if not w.is_visible():
                            continue
                        t = w.window_text() or ""
                        if not t or t in seen:
                            continue
                        seen.add(t)
                        print(f"[{dt:5.2f}] +窗口 {t!r} class={w.class_name()}")
                        is_main = (" - Snapmaker Orca" in t) or t.startswith("未命名")
                        if any(k in t for k in KEYS) and not is_main:
                            found = w
                            print(f"[{dt:5.2f}] === 命中对话框，控件如下 ===")
                            for r in dump(w):
                                print("      ", r)
                    except Exception:
                        continue
            except Exception:
                pass
            if found is not None:
                break
            time.sleep(0.5)
        # 收尾：先 OCR 读内容，再点「确认」并观察后续（是否继续加载/二次弹窗）
        if found is not None:
            try:
                from orca_perf.driver import ocr
                r = found.rectangle()
                region = {"left": r.left, "top": r.top,
                          "width": r.right - r.left, "height": r.bottom - r.top}
                img = ocr.grab(region)
                texts = ocr.get_engine().recognize(img)
                print("=== OCR 对话框文本 ===")
                print(" | ".join(t[0] for t in texts))
            except Exception as e:
                print("OCR 失败:", str(e)[:120])
            try:
                btn = next((c for c in found.descendants()
                            if (c.window_text() or "").strip() in ("确认", "确定", "OK")),
                           None)
                if btn is not None:
                    btn.click_input()
                    print("已点「确认」，继续观察 30s ...")
                else:
                    found.set_focus()
                    kb.send_keys("{ESC}")
                    print("未找到确认按钮，已 ESC")
            except Exception as e:
                print("点击失败:", str(e)[:80])
            t1 = time.perf_counter()
            for _ in range(60):
                d1 = time.perf_counter() - t1
                try:
                    for w in conn.windows():
                        try:
                            if not w.is_visible():
                                continue
                            t = w.window_text() or ""
                            if t and t not in seen:
                                seen.add(t)
                                print(f"[+{d1:5.2f}] +窗口 {t!r}")
                        except Exception:
                            continue
                except Exception:
                    pass
                time.sleep(0.5)
            # 加载是否成功：主窗标题应为项目名
            try:
                titles = [w.window_text() for w in conn.windows()
                          if w.is_visible() and w.class_name() == "wxWindowNR"]
                print(f"=== 30s 后主窗标题: {titles}")
            except Exception:
                pass
        print(f"=== 结果：{'命中对话框 ' + found.window_text() if found is not None else '60s 内未发现匹配弹窗'}")
    finally:
        try:
            dapp.quit_orca(pid, graceful_s=20)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
