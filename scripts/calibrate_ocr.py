# -*- coding: utf-8 -*-
"""OCR 信号源精度标定 —— 实测 wait_appear / wait_disappear 的判定延迟分布。

方法：tkinter 置顶窗口显示/隐藏目标文本（时刻由程序控制），
OCR 等待器轮询检测，统计"状态变化 → 检测成立"的延迟。
延迟构成 = 轮询周期（量化误差）+ 截图与识别耗时。

用法：python scripts/calibrate_ocr.py [轮数，默认 8]
输出：中位数 / P90 延迟与轮询周期建议（写入 data/cache/ocr_calibration.json）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from orca_perf.driver import ocr                      # noqa: E402
from orca_perf.stats.metrics import summarize         # noqa: E402

WORDS = ["标定目标文本"]
POLL_S = 0.25


def main(cycles: int = 8) -> int:
    import tkinter as tk

    root = tk.Tk()
    root.title("OCR-标定")
    root.attributes("-topmost", True)
    root.geometry("420x140+100+100")
    label = tk.Label(root, text=WORDS[0], font=("Microsoft YaHei", 28, "bold"))
    label.pack(expand=True, fill="both")
    root.update()

    # DPI 缩放下 tkinter 逻辑坐标 ≠ mss 物理像素：先全屏识别动态定位目标，
    # 用实际物理包围盒作为后续轮询区域（同时验证文字可被识别）。
    # 窗口首帧绘制有延迟，重试若干次。
    hits: list = []
    for _ in range(6):
        root.update(); time.sleep(0.5); root.update()
        hits = [b for t, b in ocr.get_engine().recognize(ocr.grab(None))
                if WORDS[0] in t.replace(" ", "")]
        if hits:
            break
    if not hits:
        root.destroy()
        raise SystemExit(f"标定失败：全屏未识别到目标文本 {WORDS}（检查字体/缩放/主题）")
    l, t, r, b = hits[0]
    region = {"left": max(0, l - 20), "top": max(0, t - 20),
              "width": (r - l) + 40, "height": (b - t) + 40}
    print(f"目标定位 @ {hits[0]} → 轮询区域 {region}")
    appear_lat, disappear_lat = [], []
    print(f"开始标定：{cycles} 轮，轮询 {POLL_S}s，区域 {region}")
    try:
        for i in range(cycles):
            # 隐藏 → 检测消失
            t0 = time.perf_counter()
            root.withdraw(); root.update()
            res = ocr.wait_disappear(WORDS, timeout_s=10, poll_s=POLL_S, region=region)
            disappear_lat.append(res.t_detected - t0)
            # 显示 → 检测出现
            t0 = time.perf_counter()
            root.deiconify(); root.update()
            res = ocr.wait_appear(WORDS, timeout_s=10, poll_s=POLL_S, region=region)
            appear_lat.append(res.t_detected - t0)
            print(f"  round {i+1}: 消失 {disappear_lat[-1]*1000:.0f}ms, "
                  f"出现 {appear_lat[-1]*1000:.0f}ms")
    finally:
        root.destroy()

    dis, app = summarize(disappear_lat), summarize(appear_lat)
    report = {
        "poll_s": POLL_S, "region": region, "cycles": cycles,
        "disappear_ms": {"median": round(dis.median * 1000), "p90": round(dis.p90 * 1000)},
        "appear_ms": {"median": round(app.median * 1000), "p90": round(app.p90 * 1000)},
        "note": "终点判定误差预算 = 消失型延迟（含轮询量化 + 截图识别）；"
                "S6 等 ms 级场景禁用 OCR 终点",
    }
    out = PROJECT_ROOT / "data" / "cache" / "ocr_calibration.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("已写入", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 8))
