"""OCR 信号源 —— UIA 不可见自绘控件的 fallback（路线：UIA 优先，OCR 兜底）。

能力边界（README 已述）：
- 适合：起点触发（定位+点击，识别开销排除在计时窗口外）、消失型终点
  （文字消失）；终点判定精度 = ± 轮询周期（写入 meta 备查）；
- 不适合：状态型终点（enable/可交互，OCR 认字不认状态）、S6 毫秒级场景。

干扰控制（同内存预占用的纪律）：本模块工作进程设为 BELOW_NORMAL 优先级，
可选绑定到末尾核，避免抢占被测进程调度；轮询周期与搜索区域可配置。

依赖：mss（截图）+ winocr/winsdk（Windows 自带 WinRT OCR，中文识别好、离线免费）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from orca_perf.driver.signals import TimeoutError_


# ---------------------------------------------------------------------------
# OCR 引擎封装

class WinRtOcrEngine:
    """Windows.Media.Ocr（经 winocr 封装，规避 winsdk 缓冲封送兼容问题）。

    recognize(image) 返回 [(文本, (l,t,r,b) 屏幕坐标)]。
    """

    def __init__(self, language: str = "zh-Hans-CN"):
        import winocr
        OcrEngine = getattr(winocr, "OcrEngine", None)
        if OcrEngine is None:
            try:
                from winrt.windows.media.ocr import OcrEngine
            except ImportError:
                from winsdk.windows.media.ocr import OcrEngine
        available = {l.language_tag for l in OcrEngine.available_recognizer_languages}
        if language not in available:
            raise RuntimeError(
                f"WinRT OCR 缺少语言包 {language}（可用: {sorted(available)}）；"
                "安装：设置 → 时间和语言 → 语言 → 添加语言（含 OCR 组件）"
            )
        self._lang = language
        self._recognize_sync = winocr.recognize_pil_sync

    def recognize(self, image) -> list[tuple[str, tuple[int, int, int, int]]]:
        result = self._recognize_sync(image.convert("RGB"), lang=self._lang)
        out = []
        for line in result.get("lines", []):
            text = (line.get("text") or "").strip()
            words = [w for w in line.get("words", []) if w.get("text")]
            if not text or not words:
                continue
            rects = [w["bounding_rect"] for w in words]
            l = min(r["x"] for r in rects)
            t = min(r["y"] for r in rects)
            r = max(r["x"] + r["width"] for r in rects)
            b = max(r["y"] + r["height"] for r in rects)
            out.append((text, (int(l), int(t), int(r), int(b))))
        return out


_ENGINE: WinRtOcrEngine | None = None


def get_engine() -> WinRtOcrEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = WinRtOcrEngine()
    return _ENGINE


# ---------------------------------------------------------------------------
# 低干扰配置 + 截图

def configure_low_impact(affinity_last_cores: int = 0) -> dict:
    """把当前进程（OCR 所在进程）降优先级，可选绑到末尾 N 个核。"""
    import psutil
    p = psutil.Process()
    try:
        p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    except (AttributeError, PermissionError, psutil.AccessDenied):
        pass
    applied = {"priority": "below_normal"}
    if affinity_last_cores > 0:
        try:
            cores = sorted(p.cpu_affinity())
            p.cpu_affinity(cores[-affinity_last_cores:])
            applied["affinity"] = cores[-affinity_last_cores:]
        except (psutil.AccessDenied, AttributeError):
            applied["affinity"] = "unavailable"
    return applied


def grab(region: dict | None = None):
    """截图（mss，单帧 10–30ms）。region: {"left","top","width","height"} 屏幕坐标。"""
    import io

    import mss
    from PIL import Image
    with mss.mss() as sct:
        shot = sct.grab(region or sct.monitors[1])  # 默认主屏
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


# ---------------------------------------------------------------------------
# 等待器（消失型 / 出现型）与动作触发

@dataclass
class OcrWaitResult:
    t_detected: float                    # perf_counter——判定成立的时刻
    diagnostics: list[str] = field(default_factory=list)
    polls: int = 0


def _visible_texts(region: dict | None) -> list[tuple[str, tuple]]:
    img = grab(region)
    return get_engine().recognize(img)


def _match(texts: list[tuple[str, tuple]], words: list[str]) -> tuple[str, tuple] | None:
    # WinRT 中文识别会在字间插空格（"标 定 目 标"），匹配前先做去空格归一化
    for text, box in texts:
        squeezed = text.replace(" ", "")
        for w in words:
            if w in squeezed or w in text:
                return text, box
    return None


def wait_disappear(words: list[str], timeout_s: int, poll_s: float = 0.2,
                    region: dict | None = None,
                    diag_dir: Path | None = None) -> OcrWaitResult:
    """消失型终点：任一关键词从画面消失即成立（如加载进度窗标题）。"""
    deadline = time.perf_counter() + timeout_s
    polls = 0
    last_err = None
    while time.perf_counter() < deadline:
        try:
            hit = _match(_visible_texts(region), words)
            polls += 1
            if hit is None:
                return OcrWaitResult(time.perf_counter(), polls=polls)
        except Exception as e:  # 截图/识别瞬时失败：重试而非中止
            last_err = str(e)
        time.sleep(poll_s)
    _save_diag(diag_dir, words, last_err)
    raise TimeoutError_(f"等待文字消失超时 {timeout_s}s（词: {words}; 最后错误: {last_err}）")


def wait_appear(words: list[str], timeout_s: int, poll_s: float = 0.2,
                region: dict | None = None,
                diag_dir: Path | None = None) -> OcrWaitResult:
    """出现型信号：任一关键词出现即成立。返回其坐标（供后续点击）。"""
    deadline = time.perf_counter() + timeout_s
    polls = 0
    last_err = None
    while time.perf_counter() < deadline:
        try:
            hit = _match(_visible_texts(region), words)
            polls += 1
            if hit is not None:
                return OcrWaitResult(time.perf_counter(), polls=polls)
        except Exception as e:
            last_err = str(e)
        time.sleep(poll_s)
    _save_diag(diag_dir, words, last_err)
    raise TimeoutError_(f"等待文字出现超时 {timeout_s}s（词: {words}; 最后错误: {last_err}）")


def click_text(words: list[str], timeout_s: int = 30, poll_s: float = 0.3,
               region: dict | None = None,
               diag_dir: Path | None = None) -> float:
    """起点触发：找到含关键词的文本并点击其中心。返回点击时刻（作四要素 start）。

    识别耗时不进计时窗口——点击发生前一刻才记录时间戳。
    """
    import pywinauto.mouse as mouse
    hit = None
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        try:
            hit = _match(_visible_texts(region), words)
            if hit:
                break
        except Exception:
            pass
        time.sleep(poll_s)
    if not hit:
        _save_diag(diag_dir, words, None)
        raise TimeoutError_(f"OCR 未找到可点击目标: {words}")
    text, (l, t, r, b) = hit
    cx, cy = (l + r) // 2, (t + b) // 2
    t_click = time.perf_counter()
    mouse.click(button="left", coords=(cx, cy))
    return t_click


def _save_diag(diag_dir: Path | None, words: list[str], err: str | None) -> None:
    """超时即存诊断截图（OCR 失败可回溯，弥补'识别不到只表现为超时'的静默性）。"""
    if diag_dir is None:
        return
    try:
        diag_dir.mkdir(parents=True, exist_ok=True)
        img = grab(None)
        img.save(diag_dir / f"ocr_diag_{int(time.time())}.png")
        (diag_dir / f"ocr_diag_{int(time.time())}.txt").write_text(
            f"words={words}\nlast_error={err}\n", encoding="utf-8")
    except Exception:
        pass
