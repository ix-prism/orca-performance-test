# -*- coding: utf-8 -*-
"""M6 组装可行性探测 —— 对象列表是否 UIA 可见（决定能否按组移动到新盘）。

导入 plate01 后 dump 主窗后代控件（class/text/rect），重点看对象列表
（wxDataViewCtrl 自绘则 UIA 不可见，只能坐标操作）与右键菜单是否可达。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp

PLATE = Path("cases/projects/M6_src/plate01.3mf").resolve()
OUT = Path("data/cache/m6_uia_dump.txt")


def main() -> int:
    s = get_settings()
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
            print("文件对话框未出现")
            return 1
        edits = [c for c in dlg.descendants()
                 if c.friendly_class_name() == "Edit"
                 and (c.rectangle().right - c.rectangle().left) > 500]
        max(edits, key=lambda c: c.rectangle().right - c.rectangle().left) \
            .set_edit_text(str(PLATE))
        next(c for c in dlg.descendants()
             if c.friendly_class_name() == "Button"
             and "打开" in (c.window_text() or "")).click_input()
        time.sleep(6)

        OUT.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for c in main_w.descendants():
            try:
                r = c.rectangle()
                rows.append((c.friendly_class_name(), c.class_name(),
                             (c.window_text() or "").replace("\n", " ")[:70],
                             f"{r.left},{r.top},{r.right},{r.bottom}"))
            except Exception:
                continue
        OUT.write_text("\n".join("\t".join(x) for x in rows), encoding="utf-8")
        print(f"descendants: {len(rows)} -> {OUT}")
        for cls, text in [("对象", ""), ("plate01", ""), ("Plate", "")]:
            hits = [r for r in rows if cls in r[2] or text in r[2]]
            print(f"含 '{cls}' 的控件: {hits[:6]}")
        # 对象列表候选：DataView/Tree/List 类
        cand = [r for r in rows
                if r[0] in ("Tree", "TreeItem", "List", "ListItem", "DataItem")
                or "DataView" in r[1] or "ListCtrl" in r[1] or "Tree" in r[1]]
        print(f"列表类控件: {cand[:15]}")
    finally:
        try:
            dapp.quit_orca(pid, graceful_s=30)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
