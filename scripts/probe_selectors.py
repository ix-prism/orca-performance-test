# -*- coding: utf-8 -*-
"""活体探测：对运行中的 Snapmaker Orca 双后端枚举关键控件，产出选择器清单。

用法：PYTHONPATH=src python scripts/probe_selectors.py
输出：data/cache/probe_selectors.txt（导入/切片/导出/预览/弹窗 的可用选择器与状态可读性）
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from orca_perf.config import get_settings          # noqa: E402
from orca_perf.driver import app as dapp           # noqa: E402

KEYWORDS = ["切片", "导出", "导入", "打印选项", "预览", "准备", "文件", "上传", "打印"]
OUT = PROJECT_ROOT / "data" / "cache" / "probe_selectors.txt"


def dump_backend(app_conn, backend: str, lines: list) -> None:
    lines.append(f"\n{'='*70}\n后端: {backend}\n{'='*70}")
    try:
        win = app_conn.top_window()
        lines.append(f"top_window: '{win.window_text()}' class={win.class_name()}")
    except Exception as e:
        lines.append(f"取顶层窗口失败: {type(e).__name__} {e}")
        return
    n = 0
    for c in win.descendants():
        try:
            name = str(c.window_text() or "")
            if not name or not any(k in name for k in KEYWORDS):
                continue
            rect = c.rectangle()
            if rect.width < 4 or rect.height < 4:
                continue
            try:
                enabled = c.is_enabled()
            except Exception:
                enabled = "?"
            auto = getattr(c, "automation_id", "") or ""
            lines.append(
                f"  [{c.friendly_class_name()}] '{name[:40]}' "
                f"rect=({rect.left},{rect.top},{rect.right},{rect.bottom}) "
                f"auto_id='{auto}' enabled={enabled}")
            n += 1
            if n > 60:
                lines.append("  ...(截断)")
                break
        except Exception:
            continue
    lines.append(f"命中 {n} 个控件")


def main() -> int:
    s = get_settings()
    lr = dapp.launch(s.exe_path, s.process_names, title_re=".*Orca.*")
    print(f"pid={lr.pid}")
    time.sleep(8)   # 等首页 webview 与弹窗序列沉降
    lines = [f"探测时间: {time.strftime('%Y-%m-%d %H:%M:%S')}  pid={lr.pid}",
             "窗口列表(可清理弹窗参考):"]
    from pywinauto import Application
    for backend in ("uia", "win32"):
        try:
            conn = Application(backend=backend).connect(process=lr.pid)
            wins = [w.window_text() for w in conn.windows()]
            if backend == "uia":
                lines.extend([f"  - '{t}'" for t in wins])
            dump_backend(conn, backend, lines)
        except Exception as e:
            lines.append(f"\n[{backend}] 连接失败: {e}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:60]))
    print(f"\n完整输出: {OUT}")
    dapp.quit_orca(lr.pid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
