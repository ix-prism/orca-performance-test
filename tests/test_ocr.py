# -*- coding: utf-8 -*-
"""OCR 信号源单元测试 —— fake 引擎，不依赖真实屏幕与语言包。"""
from __future__ import annotations

import time

import pytest

from orca_perf.driver import ocr
from orca_perf.driver.ocr import _match
from orca_perf.driver.signals import TimeoutError_


class FakeEngine:
    """可控假引擎：按脚本依次返回画面文本。"""

    def __init__(self, script: list[list[tuple[str, tuple]]]):
        self.script = script          # 每次 recognize 弹出一帧
        self.frames: list[str] = []

    def recognize(self, image):
        self.frames.append("called")
        return self.script.pop(0) if self.script else (self.script_last or [])

    script_last: list = []


def _patch(monkeypatch, script):
    fake = FakeEngine(script)
    monkeypatch.setattr(ocr, "get_engine", lambda: fake)
    monkeypatch.setattr(ocr, "grab", lambda region=None: object())


def test_match_cjk_space_normalization():
    """WinRT 中文识别加空格（'标 定 目 标'）也必须匹配关键词。"""
    texts = [("标 定 目 标 文 本", (1, 2, 3, 4))]
    assert _match(texts, ["标定目标文本"]) is not None
    assert _match(texts, ["加载中"]) is None
    assert _match([("Loading model", (0, 0, 1, 1))], ["Loading"]) is not None


def test_wait_disappears_when_text_gone(monkeypatch):
    frames = [
        [("正在加载 50%", (1, 1, 2, 2))],   # 还有进度词
        [("正在加载 80%", (1, 1, 2, 2))],   # 还有
        [],                                  # 消失
    ]
    _patch(monkeypatch, frames)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    res = ocr.wait_disappear(["正在加载"], timeout_s=5, poll_s=0.0)
    assert res.polls == 3


def test_wait_disappear_timeout_saves_diag(monkeypatch, tmp_path):
    # 画面持续存在进度词 → 永不消失 → 超时
    _patch(monkeypatch, [])
    import orca_perf.driver.ocr as ocr_mod
    saved = {}
    monkeypatch.setattr(ocr_mod, "_save_diag", lambda d, w, e: saved.update(w=w))
    # 让 get_engine 的假引擎每帧都返回"正在加载"
    fake = ocr_mod.get_engine()
    fake.script_last = [("正在加载", (1, 1, 2, 2))]
    monkeypatch.setattr(time, "sleep", lambda s: None)
    with pytest.raises(TimeoutError_, match="超时"):
        ocr.wait_disappear(["正在加载"], timeout_s=0.05, poll_s=0.0,
                           diag_dir=tmp_path)
    assert saved.get("w") == ["正在加载"]


def test_wait_appear(monkeypatch):
    frames = [[], [("导入完成", (5, 5, 6, 6))]]
    _patch(monkeypatch, frames)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    res = ocr.wait_appear(["导入完成"], timeout_s=5, poll_s=0.0)
    assert res.polls == 2


def test_click_text_returns_timestamp_before_click(monkeypatch):
    """起点触发：点击时刻应在识别之后返回（识别开销不进计时窗口）。"""
    clicked = {}

    def fake_click(button, coords):
        clicked["t"] = time.perf_counter()
        clicked["coords"] = coords

    import pywinauto.mouse as mouse
    _patch(monkeypatch, [[("切片", (100, 100, 200, 140))]])
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(mouse, "click", fake_click)
    t = ocr.click_text(["切片"], timeout_s=2, poll_s=0.0)
    assert t <= clicked["t"] + 1e-6      # 记录时刻不晚于点击
    assert clicked["coords"] == (150, 120)  # 文本框中心


def test_load_progress_waiter_registered():
    """WAITERS 注册表：S2 的 OCR 消失型终点已可解析（接线验证）。"""
    from orca_perf.driver.signals import WAITERS, resolve_waiter
    assert "load_progress_closed" in WAITERS
    assert callable(resolve_waiter("load_progress_closed"))
