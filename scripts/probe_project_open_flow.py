# -*- coding: utf-8 -*-
"""项目打开全流程探测 —— 两个确认弹窗 + 打印机下拉切换（Bambu → Snapmaker U1）。

录屏确认的人工步骤：打开项目 → 数值替换信息框确认 → 自定义预设确认 →
打印机下拉切 Snapmaker U1（工艺自动跟随）→ 切片 → 导出。
本脚本逐 0.3s 枚举窗口，自动点确认并 dump 打印机下拉的真实控件结构，
为 load_model 的自动化提供选择器依据。

用法：
  python scripts/probe_project_open_flow.py <3mf路径>
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp

MODEL = Path(sys.argv[1]).resolve()
MAX_WAIT = 60


def dump(dlg) -> list[tuple[str, str, str]]:
    rows = []
    for c in dlg.descendants():
        try:
            txt = (c.window_text() or "").replace("\n", " ")[:90]
            r = c.rectangle()
            if txt:
                rows.append((c.friendly_class_name(), f"{r.left},{r.top}", txt))
        except Exception:
            continue
    return rows


def confirm(dlg) -> bool:
    for c in dlg.descendants():
        try:
            if (c.window_text() or "").strip() in ("确认", "确定", "OK"):
                c.click_input()
                return True
        except Exception:
            continue
    return False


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
        t0 = time.perf_counter()

        handled: dict[str, int] = {}
        loaded_at = None
        deadline = time.perf_counter() + MAX_WAIT
        while time.perf_counter() < deadline:
            dt = time.perf_counter() - t0
            titles = []
            try:
                titles = [w for w in conn.windows() if w.is_visible()]
            except Exception:
                pass
            for w in titles:
                try:
                    t = w.window_text() or ""
                except Exception:
                    continue
                if "Snapmaker Orca 信息" in t and handled.get("info", 0) < 1:
                    print(f"[{dt:5.2f}] 信息框控件: {dump(w)}")
                    ok = confirm(w)
                    handled["info"] = 1
                    print(f"[{dt:5.2f}] 信息框确认={ok}")
                elif "自定义的预设" in t and handled.get("preset", 0) < 1:
                    print(f"[{dt:5.2f}] 预设框控件: {dump(w)}")
                    ok = confirm(w)
                    handled["preset"] = 1
                    print(f"[{dt:5.2f}] 预设框确认={ok}")
            # 加载完成：主窗标题含模型名（去扩展名首 6 字）
            stem = MODEL.stem[:6]
            try:
                if loaded_at is None and stem in (main_w.window_text() or ""):
                    loaded_at = dt
                    print(f"[{dt:5.2f}] 项目已加载，标题={main_w.window_text()!r}")
                    break
            except Exception:
                pass
            time.sleep(0.3)

        # dump 左侧面板下拉控件（打印机/工艺/耗材）
        time.sleep(1.5)
        combos = []
        for c in main_w.descendants():
            try:
                cls = c.friendly_class_name()
                txt = (c.window_text() or "").replace("\n", " ")[:70]
                r = c.rectangle()
                if cls in ("ComboBox", "Choice", "PopupButton") or "Combo" in c.class_name():
                    combos.append((cls, c.class_name(), txt, f"{r.left},{r.top},{r.right},{r.bottom}"))
            except Exception:
                continue
        print("=== 下拉控件候选 ===")
        for c in combos[:15]:
            print("   ", c)

        # 尝试展开文本含 Bambu 的下拉，dump 菜单项
        target = next((c for c in main_w.descendants()
                       if "Bambu Lab P1S" in (c.window_text() or "")
                       and c.friendly_class_name() in ("ComboBox", "Choice")), None)
        if target is not None:
            print(f"=== 点击打印机下拉: {target.window_text()!r}")
            target.click_input()
            time.sleep(0.8)
            try:
                for w in conn.windows():
                    if not w.is_visible():
                        continue
                    t = w.window_text() or ""
                    if t and "Snapmaker Orca" not in t:
                        print(f"弹出窗口 {t!r}: {dump(w)[:20]}")
            except Exception:
                pass
            # 尝试用键盘选择（下拉展开后输入首字母/方向键不可靠，先打印信息）
            kb.send_keys("{ESC}")
        print(f"=== 流程结束：info={handled.get('info')} preset={handled.get('preset')} "
              f"loaded_at={loaded_at}")
    finally:
        try:
            dapp.quit_orca(pid, graceful_s=20)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
