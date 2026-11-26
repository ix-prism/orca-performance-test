# -*- coding: utf-8 -*-
"""STEP 导入时序探测 —— 标定 S2 的 STEP 样本终点信号（一次性工具）。

背景：STEP 导入会先弹 "Step file import parameters"（内含三角面数预计算），
其 OK 按钮为自绘控件（wxWindowNR），需按文本或回车确认。本脚本逐 0.3s
追踪「载入中...」窗口与对象列表，标定参数框/进度窗/对象出现三者的时序。

用法：
  python scripts/probe_step_import.py [模型路径]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp

STEP = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
    "cases/models/M8/M8_assembly.step").resolve()


def has_title(conn, keyword: str) -> bool:
    try:
        for w in conn.windows():
            try:
                if keyword in (w.window_text() or ""):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def dump_descendants(dlg, limit: int = 40) -> list[tuple[str, str, str]]:
    rows = []
    for c in dlg.descendants():
        try:
            rows.append((c.friendly_class_name(), c.class_name(),
                         (c.window_text() or "").replace("\n", " ")[:60]))
        except Exception:
            continue
        if len(rows) >= limit:
            break
    return rows


def main() -> int:
    s = get_settings()
    print(f"launch ... step={STEP}")
    lr = dapp.launch(s.exe_path, s.process_names)
    pid = lr.pid
    import pywinauto.keyboard as kb
    try:
        conn = dapp._connect(pid)
        main_w = dapp._focus_main(conn)
        time.sleep(0.3)
        kb.send_keys("^i")
        dlg = dapp._dialog_by_title(conn, "选择一个或多个文件", timeout_s=8)
        if dlg is None:
            print("!! 文件对话框未出现")
            return 1
        edits = [c for c in dlg.descendants()
                 if c.friendly_class_name() == "Edit"
                 and (c.rectangle().right - c.rectangle().left) > 500]
        max(edits, key=lambda c: c.rectangle().right - c.rectangle().left) \
            .set_edit_text(str(STEP))
        open_btn = next(c for c in dlg.descendants()
                        if c.friendly_class_name() == "Button"
                        and "打开" in (c.window_text() or ""))
        t0 = time.perf_counter()
        open_btn.click_input()
        print(f"[{0.00:6.2f}] 点击打开")

        confirmed = False
        t_param_seen = None
        t_param_gone = None
        t_ocr_seen = None
        t_ocr_gone = None
        for _ in range(240):                      # 最长 72s
            dt = time.perf_counter() - t0
            if t_param_seen is None and has_title(conn, "Step file import parameters"):
                t_param_seen = dt
                print(f"[{dt:6.2f}] 参数框出现")
                dlg2 = dapp._dialog_by_title(
                    conn, "Step file import parameters", timeout_s=0.1)
                if dlg2 is not None and not confirmed:
                    for row in dump_descendants(dlg2):
                        print(f"          desc {row}")
                    kb.send_keys("{ENTER}")
                    confirmed = True
                    print(f"[{dt:6.2f}] 参数框已回车确认")
            if t_param_seen is not None and t_param_gone is None \
                    and not has_title(conn, "Step file import parameters"):
                t_param_gone = dt
                print(f"[{dt:6.2f}] 参数框消失")
            if t_ocr_seen is None and has_title(conn, "载入中"):
                t_ocr_seen = dt
                print(f"[{dt:6.2f}] 进度窗出现(载入中)")
            if t_ocr_seen is not None and t_ocr_gone is None \
                    and not has_title(conn, "载入中"):
                t_ocr_gone = dt
                print(f"[{dt:6.2f}] 进度窗消失(载入中)")
            if t_param_gone is not None and t_ocr_gone is not None:
                break
            time.sleep(0.3)

        # 对象列表：打印准备页树/列表文本
        try:
            texts = []
            for c in main_w.descendants():
                try:
                    if c.friendly_class_name() in ("TreeItem", "ListItem"):
                        t = (c.window_text() or "").strip()
                        if t:
                            texts.append(t)
                except Exception:
                    continue
            print(f"对象列表项（前 25）: {texts[:25]}")
        except Exception as e:
            print(f"对象列表读取失败: {e}")
        print(f"=== 参数框: {t_param_seen}→{t_param_gone}  "
              f"载入中: {t_ocr_seen}→{t_ocr_gone}  确认方式=Enter({confirmed})")
    finally:
        try:
            dapp.quit_orca(pid, graceful_s=30)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
