# -*- coding: utf-8 -*-
"""纯 Win32/wx GUI 自动化扩展的离线单元测试（全 Mock，不注入真实鼠键、不启动 Orca）。"""
from __future__ import annotations

import json
import struct
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from orca_perf.config import get_settings, scenario_four_elements
from orca_perf.core import project_norm as pn
from orca_perf.core.storage import RunStore
from orca_perf.driver import app as dapp
from orca_perf.driver import win32gui as wg
from orca_perf.parser import gcode_check
from orca_perf.scenarios import REGISTRY, create as create_scenario
from orca_perf.scenarios.base import ScenarioContext
from orca_perf.scenarios import s3_slice, s4_export, s5_resource, s6_dialogs, s7_long_stability


class _Rect:
    def __init__(self, left: int, top: int, right: int, bottom: int):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class _FakeCtrl:
    def __init__(
        self,
        handle: int,
        text: str = "",
        cls: str = "wxWindowNR",
        rect: tuple[int, int, int, int] = (0, 0, 100, 30),
        visible: bool = True,
        enabled: bool = True,
        children: list["_FakeCtrl"] | None = None,
        friendly_cls: str | None = None,
    ):
        self.handle = handle
        self._text = text
        self._cls = cls
        self._rect = _Rect(*rect)
        self._visible = visible
        self._enabled = enabled
        self._children = list(children or [])
        self._friendly = friendly_cls or cls
        self.clicks = 0

    def window_text(self) -> str:
        return self._text

    def class_name(self) -> str:
        return self._cls

    def friendly_class_name(self) -> str:
        return self._friendly

    def rectangle(self) -> _Rect:
        return self._rect

    def is_visible(self) -> bool:
        return self._visible

    def is_enabled(self) -> bool:
        return self._enabled

    def descendants(self) -> list["_FakeCtrl"]:
        out: list[_FakeCtrl] = []
        for ch in self._children:
            out.append(ch)
            out.extend(ch.descendants())
        return out

    def click(self) -> None:
        self.clicks += 1


# ------------------------------------------------------------------ 1. HMENU 树与查找


def test_read_menu_tree_and_find_menu_item_id(monkeypatch):
    """支持 MN_GETHMENU 树递归读取、&/\\t/... 归一化、中英文别名以及禁用项过滤。"""
    sub_export = 2002
    root_menu = 1001
    menus = {
        root_menu: [
            (101, "保存项目(&S)\tCtrl+S", 0, 0),
            (102, "项目另存为...\tCtrl+Shift+S", 0, 0),
            (0, "导出(&E)", sub_export, 0),
        ],
        sub_export: [
            (201, "导出通用 3MF...", 0, 0),
            (202, "导出所有对象为一个STL…", 0, 0),
            (203, "Export G-code...", 0, wg.MF_GRAYED),
        ],
    }

    class _MockU32:
        def GetMenuItemCount(self, hmenu):
            return len(menus.get(int(hmenu.value if hasattr(hmenu, "value") else hmenu), []))

        def GetMenuStringW(self, hmenu, idx, buf, size, _flag):
            hm = int(hmenu.value if hasattr(hmenu, "value") else hmenu)
            lbl = menus[hm][idx][1]
            buf.value = lbl
            return len(lbl)

        def GetMenuState(self, hmenu, idx, _flag):
            hm = int(hmenu.value if hasattr(hmenu, "value") else hmenu)
            return menus[hm][idx][3]

        def GetMenuItemInfoW(self, hmenu, idx, _by_pos, info_ptr):
            hm = int(hmenu.value if hasattr(hmenu, "value") else hmenu)
            wid, _lbl, sub_h, _st = menus[hm][idx]
            info = info_ptr._obj
            info.wID = wid
            info.hSubMenu = sub_h or None
            return 1

    monkeypatch.setattr(wg, "u32", _MockU32())
    tree = wg.read_menu_tree(root_menu)
    assert len(tree) == 3
    assert tree[0]["label"] == "保存项目(s)"
    assert tree[1]["label"] == "项目另存为"

    # 多级路径匹配英文与中文别名
    assert wg.find_menu_item_id(tree, [("Export", "导出"), ("Export Generic 3MF", "导出通用 3MF")]) == (201, "导出通用 3MF...")
    # 单层路径递归下钻
    assert wg.find_menu_item_id(tree, [("Export all objects as one STL", "导出所有对象为一个STL")]) == (202, "导出所有对象为一个STL…")
    # 灰显项默认跳过，allow_disabled=True 时可见
    assert wg.find_menu_item_id(tree, [("Export", "导出"), ("Export G-code", "导出 G-code")]) is None
    assert wg.find_menu_item_id(tree, [("Export", "导出"), ("Export G-code",)], allow_disabled=True) == (203, "Export G-code...")


# ------------------------------------------------------------------ 2. BBLTopbar 原生菜单与光标保护


def test_open_topbar_menu_and_invoke_command_parks_cursor(monkeypatch):
    """SetCursorPos 先定位再非阻塞点击；错菜单退避并移离顶栏；WM_COMMAND 正确派发 wID。"""
    wg._TOPBAR_OFFSET_CACHE.clear()
    events: list[tuple] = []
    state = {"active_menu": None}

    topbar = _FakeCtrl(11, text="control", rect=(0, 0, 1200, 32))
    main_w = _FakeCtrl(10, text="Demo - Snapmaker Orca", rect=(0, 0, 1920, 1080), children=[topbar])

    # 偏移 44 -> 弹出错菜单(无 marker)，偏移 32 -> 弹出真实 File 菜单
    wrong_hmenu = 9001
    file_hmenu = 9002
    menus_data = {
        wrong_hmenu: [(301, "Unknown", 0, 0)],
        file_hmenu: [(401, "Open Project\tCtrl+O", 0, 0), (402, "Export", 9003, 0)],
        9003: [(403, "Export Generic 3MF...", 0, 0)],
    }

    class _MockU32:
        def GetDpiForWindow(self, _hwnd):
            return 96

        def IsWindowVisible(self, hwnd):
            h = int(hwnd.value if hasattr(hwnd, "value") else hwnd)
            return h == 777 and state["active_menu"] is not None

        def GetWindowThreadProcessId(self, _hwnd, pid_ptr):
            pid_ptr._obj.value = 5555
            return 1

        def GetClassNameW(self, _hwnd, buf, _n):
            buf.value = "#32768"
            return 6

        def GetWindowRect(self, hwnd, rc_ptr):
            h = int(hwnd.value if hasattr(hwnd, "value") else hwnd)
            rc = rc_ptr._obj
            if h == 777:
                rc.left, rc.top, rc.right, rc.bottom = 20, 32, 220, 260
            else:
                rc.left, rc.top, rc.right, rc.bottom = 0, 0, 1920, 1080
            return 1

        def EnumWindows(self, cb, _lp):
            if state["active_menu"] is not None:
                cb(777, 0)
            return 1

        def SetCursorPos(self, x, y):
            events.append(("SetCursorPos", x, y))
            return 1

        def SendMessageTimeoutW(self, hwnd, msg, wp, lp, _flags, _to, _res):
            h = int(hwnd.value if hasattr(hwnd, "value") else hwnd)
            events.append(("SendTimeout", h, msg, int(wp.value if hasattr(wp, "value") else wp)))
            if msg == wg.WM_CANCELMODE:
                state["active_menu"] = None
            return 1

        def PostMessageW(self, hwnd, msg, wp, lp):
            h = int(hwnd.value if hasattr(hwnd, "value") else hwnd)
            lp_v = int(lp.value if hasattr(lp, "value") else lp)
            events.append(("Post", h, msg, int(wp), lp_v))
            if h == topbar.handle and msg == wg.WM_LBUTTONUP:
                x_client = lp_v & 0xFFFF
                state["active_menu"] = file_hmenu if x_client == 32 else wrong_hmenu
            return 1

        def SendMessageW(self, hwnd, msg, _wp, _lp):
            if msg == wg.MN_GETHMENU:
                return state["active_menu"] or 0
            return 0

        def GetMenu(self, _hwnd):
            return 0

        def GetMenuItemCount(self, hmenu):
            hm = int(hmenu.value if hasattr(hmenu, "value") else hmenu)
            return len(menus_data.get(hm, []))

        def GetMenuStringW(self, hmenu, idx, buf, _sz, _flag):
            hm = int(hmenu.value if hasattr(hmenu, "value") else hmenu)
            lbl = menus_data[hm][idx][1]
            buf.value = lbl
            return len(lbl)

        def GetMenuState(self, hmenu, idx, _flag):
            return 0

        def GetMenuItemInfoW(self, hmenu, idx, _by_pos, info_ptr):
            hm = int(hmenu.value if hasattr(hmenu, "value") else hmenu)
            wid, _lbl, sub_h, _st = menus_data[hm][idx]
            info = info_ptr._obj
            info.wID = wid
            info.hSubMenu = sub_h or None
            return 1

    monkeypatch.setattr(wg, "u32", _MockU32())
    monkeypatch.setattr(wg, "safe_windows", lambda _c: [main_w])

    wid, lbl = wg.invoke_topbar_command(
        main_w, 5555, "file", [("导出", "Export"), ("导出通用 3MF", "Export Generic 3MF")],
    )
    assert wid == 403
    assert "Generic 3MF" in lbl
    # 确认缓存命中正确偏移 32
    assert wg._TOPBAR_OFFSET_CACHE["file"] == 32
    # 确认发 WM_COMMAND(403) 到主窗，且先 SetCursorPos 后 post_click (MOUSEMOVE -> LBUTTONDOWN -> LBUTTONUP)
    cmd_ev = [e for e in events if e[0] == "SendTimeout" and e[1] == main_w.handle and e[2] == wg.WM_COMMAND]
    assert cmd_ev == [("SendTimeout", main_w.handle, wg.WM_COMMAND, 403)]
    first_pos_idx = next(i for i, e in enumerate(events) if e[0] == "SetCursorPos" and e[1] == 44)
    tb_posts = [e[2] for e in events if e[0] == "Post" and e[1] == topbar.handle][:3]
    assert tb_posts == [wg.WM_MOUSEMOVE, wg.WM_LBUTTONDOWN, wg.WM_LBUTTONUP]
    first_btn_idx = next(i for i, e in enumerate(events) if e[0] == "Post" and e[2] == wg.WM_LBUTTONDOWN)
    assert first_pos_idx < first_btn_idx
    # 确认在取消错误菜单之前先把光标停到顶栏下方 (y = 32 + 24 = 56)
    park_before_cancel = [e for e in events if e[0] == "SetCursorPos" and e[2] == 56]
    assert park_before_cancel


def test_open_import_dialog_and_uac_overlay_filter(monkeypatch):
    """open_import_dialog 优先走 File->Import 菜单且不触发 SendInput；measure_dialog_open 忽略 UAC 覆盖窗。"""
    main_w = _FakeCtrl(10, text="未命名 - Snapmaker Orca", rect=(0, 0, 1920, 1080))
    uac_overlay = _FakeCtrl(20, text="", cls="UAC_InputIndicatorOverlayWnd")
    uac_title = _FakeCtrl(21, text="UAC Input Indicator", cls="SomeWnd")
    import_dlg = _FakeCtrl(30, text="选择一个或多个文件（3mf/step/stl/svg/obj/amf）：", cls="#32770")
    pref_dlg = _FakeCtrl(31, text="偏好设置", cls="#32770")

    state = {"import_open": False, "pref_created": False}
    menu_calls: list[tuple] = []

    def _mock_invoke(_mw, _pid, kind, path, timeout_s=3.0):
        menu_calls.append((kind, path))
        state["import_open"] = True
        return 341, "导入 3MF/STL/STEP"

    class _MockU32:
        def _hv(self, h):
            return int(h.value if hasattr(h, "value") else h)

        def IsZoomed(self, _h):
            return 1

        def IsWindowVisible(self, h):
            return self._hv(h) != pref_dlg.handle or pref_dlg._visible

        def IsWindow(self, _h):
            return True

        def IsWindowEnabled(self, _h):
            return 1

        def SetCursorPos(self, _x, _y):
            return 1

        def EnumChildWindows(self, _p, _cb, _lp):
            return 1

        def PostMessageW(self, hwnd, msg, _wp, _lp):
            hv = self._hv(hwnd)
            if hv == main_w.handle and msg == wg.WM_COMMAND:
                state["pref_created"] = True
                pref_dlg._visible = True
            elif hv == pref_dlg.handle and msg == wg.WM_CLOSE:
                pref_dlg._visible = False
            return 1

        def SendMessageTimeoutW(self, _hwnd, _msg, _wp, _lp, _f, _t, _r):
            return 1

    monkeypatch.setattr(wg, "u32", _MockU32())
    monkeypatch.setattr(wg, "invoke_topbar_command", _mock_invoke)
    monkeypatch.setattr(wg, "find_topbar_hwnd", lambda _m: (11, (0, 0, 1920, 55)))
    monkeypatch.setattr(wg, "close_menu_windows", lambda _p, park_xy=None: None)
    monkeypatch.setattr(
        wg, "safe_windows",
        lambda _c: [main_w, uac_overlay, uac_title]
        + ([import_dlg] if state["import_open"] else [])
        + ([pref_dlg] if state["pref_created"] else []),
    )
    monkeypatch.setattr(
        wg, "open_topbar_menu",
        lambda _mw, _pid, kind, timeout_s=2.0: (
            99, 100, [{"label": "偏好设置", "raw_label": "偏好设置", "wID": 388, "disabled": False, "submenu": []}]
        ),
    )

    dlg = wg.open_import_dialog(object(), main_w, 5555, timeout_s=1.0)
    assert dlg is import_dlg
    assert menu_calls == [("file", [("导入", "Import"), ("3MF/STL/STEP",)])]

    pref_dlg._visible = False
    res1 = wg.measure_dialog_open(object(), main_w, 5555, "preferences", timeout_s=1.0)
    assert res1["title"] == "偏好设置" and res1["class_name"] == "#32770"
    assert pref_dlg._visible is False
    # 二次打开同一隐藏缓存单例 HWND 仍可被识别并测量
    res2 = wg.measure_dialog_open(object(), main_w, 5555, "preferences", timeout_s=1.0)
    assert res2["title"] == "偏好设置" and res2["close_method"] == "wm_close"


# ------------------------------------------------------------------ 3. StepMeshDialog wxID_OK=5100


def test_click_wx_dialog_button_and_step_dialog(monkeypatch):
    """StepMeshDialog 使用 GetDlgCtrlID == 5100 (wxID_OK) + WM_LBUTTONDOWN/UP 关闭。"""
    sent: list[tuple[int, int, int]] = []
    dlg_state = {"visible": True}

    ok_btn = _FakeCtrl(802, text="确认", cls="wxWindowNR", rect=(100, 200, 180, 232))
    cancel_btn = _FakeCtrl(803, text="取消", cls="wxWindowNR", rect=(200, 200, 280, 232))
    dlg = _FakeCtrl(800, text="Step file import parameters", cls="#32770", rect=(50, 50, 400, 260),
                    children=[ok_btn, cancel_btn])

    class _MockU32:
        def EnumChildWindows(self, _parent, cb, _lp):
            cb(802, 0)
            cb(803, 0)
            return 1

        def GetDlgCtrlID(self, hwnd):
            h = int(hwnd.value if hasattr(hwnd, "value") else hwnd)
            return {802: wg.WXID_OK, 803: wg.WXID_CANCEL}.get(h, 0)

        def IsWindowVisible(self, hwnd):
            h = int(hwnd.value if hasattr(hwnd, "value") else hwnd)
            if h == 800:
                return dlg_state["visible"]
            return True

        def IsWindow(self, _hwnd):
            return True

        def GetWindowRect(self, hwnd, rc_ptr):
            h = int(hwnd.value if hasattr(hwnd, "value") else hwnd)
            rc = rc_ptr._obj
            r = {802: (100, 200, 180, 232), 803: (200, 200, 280, 232)}.get(h, (50, 50, 400, 260))
            rc.left, rc.top, rc.right, rc.bottom = r
            return 1

        def GetWindowTextLengthW(self, _hwnd):
            return 0

        def SendMessageTimeoutW(self, hwnd, msg, wp, _lp, _flags, _to, _res):
            h = int(hwnd.value if hasattr(hwnd, "value") else hwnd)
            sent.append((h, msg, int(wp.value if hasattr(wp, "value") else wp)))
            if h == 802 and msg == wg.WM_LBUTTONUP:
                dlg_state["visible"] = False
            return 1

    monkeypatch.setattr(wg, "u32", _MockU32())
    monkeypatch.setattr(dapp, "_dialog_by_title",
                        lambda _c, kw, timeout_s=0: dlg if (dlg_state["visible"] and "Step" in kw) else None)
    assert dapp.confirm_step_import_dialog(object(), timeout_s=0.1, settle_s=0.5) == "confirmed"
    assert (802, wg.WM_LBUTTONDOWN, wg.MK_LBUTTON) in sent
    assert (802, wg.WM_LBUTTONUP, 0) in sent

    # 不出现时返回 absent；点不掉时走 VK_RETURN 兜底并报告 stuck
    monkeypatch.setattr(dapp, "_dialog_by_title", lambda _c, kw, timeout_s=0: None)
    assert dapp.confirm_step_import_dialog(object(), timeout_s=0.05) == "absent"


def test_slice_all_mode_switches_split_button(monkeypatch):
    """S3 slice_plate(..., slice_all=True) 通过切片下拉弹层切到「切片所有盘」并完成状态机。"""
    main_w = _FakeCtrl(10, text="M6.3mf - Snapmaker Orca", rect=(0, 0, 1920, 1080))
    opt_btn = _FakeCtrl(21, text="", cls="wxWindowNR", rect=(1560, 80, 1574, 108))
    sbtn = _FakeCtrl(22, text="切片单盘", cls="wxWindowNR", rect=(1576, 80, 1690, 108), enabled=True)
    action_btn = _FakeCtrl(23, text="打印", cls="wxWindowNR", rect=(1700, 80, 1810, 108), enabled=False)
    panel_item = _FakeCtrl(31, text="切片所有盘", cls="wxWindowNR", rect=(1560, 112, 1690, 140))
    panel = _FakeCtrl(30, text="panel", cls="wxWindowNR", rect=(1558, 110, 1694, 144), children=[panel_item])

    state = {"panel_open": False, "sliced": False}

    class _MockSliceBtn(_FakeCtrl):
        def click(self):
            super().click()
            state["sliced"] = True
            self._enabled = False
            action_btn._enabled = True

    class _MockOptBtn(_FakeCtrl):
        def click(self):
            super().click()
            state["panel_open"] = True

    sbtn = _MockSliceBtn(22, text="切片单盘", cls="wxWindowNR", rect=(1576, 80, 1690, 108), enabled=True)
    opt_btn = _MockOptBtn(21, text="", cls="wxWindowNR", rect=(1560, 80, 1574, 108))
    main_w._children = [opt_btn, sbtn, action_btn]

    class _MockU32:
        def IsWindow(self, _h):
            return True

        def IsWindowEnabled(self, h):
            if int(h) == action_btn.handle:
                return action_btn._enabled
            if int(h) == sbtn.handle:
                return sbtn._enabled
            return True

        def SendMessageW(self, h, msg, _wp, _lp):
            if int(h) == panel_item.handle and msg == wg.WM_LBUTTONUP:
                sbtn._text = "切片所有盘"
                state["panel_open"] = False
            return 0

    monkeypatch.setattr(wg, "u32", _MockU32())
    monkeypatch.setattr(wg, "safe_windows", lambda _c: [main_w, panel] if state["panel_open"] else [main_w])

    res = wg.slice_plate(object(), main_w, timeout_s=5.0, proc_alive=lambda: True, slice_all=True)
    assert res["slice_mode"] == "all"
    assert res["evidence"] == "win32_action_btn_enabled"
    assert sbtn._text == "切片所有盘"
    assert sbtn.clicks == 1


# ------------------------------------------------------------------ 4. S3 参数扫描 3MF 工厂


def test_make_param_variant_3mf_and_sweep_presets(tmp_path):
    """S3 变体工厂不篡改原文件，兼容原生与第三方工程，且可通过 preset 核对。"""
    src_native = tmp_path / "m2_u1.3mf"
    with zipfile.ZipFile(src_native, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
        z.writestr("Metadata/project_settings.config", json.dumps({
            "printer_settings_id": "Snapmaker U1 (0.4 nozzle)",
            "print_settings_id": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)",
            "layer_height": "0.2",
            "wall_loops": "2",
            "sparse_infill_density": "15%",
            "enable_support": "0",
            "post_process": ["C:/evil.exe"],
        }))
    orig_bytes = src_native.read_bytes()

    dst = tmp_path / "work" / "m2_tree.3mf"
    info = pn.make_param_variant_3mf(src_native, dst, pn.S3_SWEEP_PRESETS["support_tree"])
    assert src_native.read_bytes() == orig_bytes
    assert info["config_mode"] == "native_variant"
    cfg = pn.read_project_settings(dst)
    assert cfg["enable_support"] == "1"
    assert cfg["support_type"] == "tree(auto)"
    assert cfg["post_process"] == []
    assert "enable_support" in cfg["different_settings_to_system"][0]
    assert "support_type" in cfg["different_settings_to_system"][0]

    # 生成 G-code 后可验证树状支撑参数生效
    g_ok = tmp_path / "tree.gcode"
    g_ok.write_text(
        "G1 X1 Y1\n" * 50
        + "; CONFIG_BLOCK_START\n"
        + "; printer_settings_id = Snapmaker U1 (0.4 nozzle)\n"
        + "; enable_support = 1\n"
        + "; support_type = tree(auto)\n"
        + "; post_process = \n"
        + "; CONFIG_BLOCK_END\n",
        encoding="utf-8",
    )
    pc = gcode_check.verify_presets(g_ok, info["expect"])
    assert pc.ok, pc.reason

    g_bad = tmp_path / "wrong.gcode"
    g_bad.write_text(
        "G1 X1 Y1\n" * 50
        + "; CONFIG_BLOCK_START\n"
        + "; printer_settings_id = Snapmaker U1 (0.4 nozzle)\n"
        + "; enable_support = 0\n"
        + "; support_type = normal(auto)\n"
        + "; post_process = \n"
        + "; CONFIG_BLOCK_END\n",
        encoding="utf-8",
    )
    assert not gcode_check.verify_presets(g_bad, info["expect"]).ok

    # 第三方工程 + 批量扫描生成全部 9 个 S3_SWEEP_PRESETS
    src_bambu = tmp_path / "bambu.3mf"
    with zipfile.ZipFile(src_bambu, "w") as z:
        z.writestr("3D/3dmodel.model", '<model><build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 128 128 0"/></build></model>')
        z.writestr("Metadata/project_settings.config", json.dumps({
            "printer_settings_id": "Bambu Lab P1S 0.4 nozzle",
            "printable_area": ["0x0", "256x0", "256x256", "0x256"],
        }))
    u1_cfg = {
        "printer_settings_id": "Snapmaker U1 (0.4 nozzle)",
        "print_settings_id": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)",
        "printable_area": ["0x0", "270x0", "270x270", "0x270"],
        "layer_height": "0.2",
    }
    sweep = pn.build_sweep_variants(src_bambu, tmp_path / "sweep", base_u1_cfg=u1_cfg)
    assert len(sweep) == len(pn.S3_SWEEP_PRESETS)
    assert all(v["config_mode"] == "u1_normalized_variant" and v["path"].is_file() for v in sweep)


# ------------------------------------------------------------------ 5. S4 多格式与吞吐校验


def test_s4_export_multi_format_and_cli_flag(monkeypatch, tmp_path):
    """S4 支持 3mf_normal / 3mf_compact / stl 校验与吞吐计算，且 CLI --format 生效。"""
    monkeypatch.setattr(s4_export.signals, "wait_file_write_complete", lambda p, timeout_s=600: 10.5)

    def _mock_export_file(_pid, out_path: Path, fmt: str = "gcode", timeout_s: float = 60):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if fmt == "3mf_normal":
            with zipfile.ZipFile(out_path, "w") as z:
                z.writestr("3D/3dmodel.model", "<model/>" * 50)
                z.writestr("Metadata/project_settings.config", "{}")
        elif fmt == "3mf_compact":
            with zipfile.ZipFile(out_path, "w") as z:
                z.writestr("3D/3dmodel.model", "<model/>" * 50)
        elif fmt == "stl":
            # 100 个三角形的合规二进制 STL
            out_path.write_bytes(b"hdr".ljust(80, b"\0") + struct.pack("<I", 100) + (b"\0" * 5000))
        return {"t_start": 10.0, "channel": f"mock_{fmt}", "format": fmt}

    monkeypatch.setattr(s4_export.dapp, "export_file", _mock_export_file)
    fe = scenario_four_elements("S4")
    settings = get_settings()

    for fmt in ("3mf_normal", "3mf_compact", "stl"):
        ctx = ScenarioContext(
            store=RunStore(tmp_path / "runs"),
            settings=settings,
            four_elements=fe,
            params={"pid": 123, "sample": "M2", "format": fmt, "out_dir": str(tmp_path / "out")},
        )
        res = s4_export.S4Export().execute(ctx)
        assert res.ok, f"{fmt} failed: {res.failure}"
        assert res.metrics["format"] == fmt
        assert "export_mb_s" in res.metrics

    # 损坏的 STL（长度与面数不匹配）必须判失败
    monkeypatch.setattr(
        s4_export.dapp, "export_file",
        lambda _pid, out_path, fmt="stl", timeout_s=60: (
            out_path.write_bytes(b"hdr".ljust(80, b"\0") + struct.pack("<I", 10) + b"\0" * 20),
            {"t_start": 10.0, "channel": "bad_stl", "format": "stl"},
        )[1],
    )
    bad_ctx = ScenarioContext(
        store=RunStore(tmp_path / "runs"),
        settings=settings,
        four_elements=fe,
        params={"pid": 123, "sample": "M2", "format": "stl", "out_dir": str(tmp_path / "out")},
    )
    bad_res = s4_export.S4Export().execute(bad_ctx)
    assert not bad_res.ok and "STL" in bad_res.failure

    # CLI --format 解析校验
    from orca_perf import cli
    import argparse
    captured_ns = {}
    orig_parse = argparse.ArgumentParser.parse_args
    monkeypatch.setattr(cli, "_validate_config_or_exit", lambda: None)
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args",
                        lambda self, a=None, ns=None: captured_ns.setdefault("ns", orig_parse(self, a, ns)))
    monkeypatch.setattr(cli, "cmd_run", lambda _a: 0)
    assert cli.main(["run", "--scenario", "S4", "--format", "3mf_compact", "--model", str(tmp_path / "x.3mf")]) == 0
    assert captured_ns["ns"].format == "3mf_compact"


# ------------------------------------------------------------------ 6. S6 注册、聚合与 S3 细分检查


def test_s6_dialogs_registered_and_aggregates(monkeypatch, tmp_path):
    assert "S6" in REGISTRY
    sc = create_scenario("S6")
    calls: list[str] = []
    quit_calls: list[int] = []

    monkeypatch.setattr(s6_dialogs.dapp, "launch", lambda *a, **kw: SimpleNamespace(pid=4321))
    monkeypatch.setattr(s6_dialogs.dapp, "goto_prepare_tab", lambda pid: None)
    monkeypatch.setattr(s6_dialogs.dapp, "quit_orca", lambda pid, graceful_s=30: quit_calls.append(pid) or "graceful")

    def _mock_measure(pid, dlg_key, timeout_s=15.0, via="menu"):
        calls.append(dlg_key)
        val = {"preferences": 120.0, "about": 45.0}[dlg_key]
        return {"dialog": dlg_key, "t_start": 1.0, "t_end": 1.0 + val / 1000.0,
                "duration_ms": val, "title": dlg_key, "class_name": "#32770",
                "evidence": "win32_dialog_visible_enabled", "close_method": "wx_ctrl_id_5101_lclick"}

    monkeypatch.setattr(s6_dialogs.dapp, "measure_dialog", _mock_measure)
    ctx = ScenarioContext(
        store=RunStore(tmp_path / "runs"),
        settings=get_settings(),
        four_elements=scenario_four_elements("S6"),
        params={"dialogs": "preferences,about", "repeat": 3},
    )
    res = sc.execute(ctx)
    assert res.ok, res.failure
    assert quit_calls == [4321]
    assert len(calls) == 6
    assert res.metrics["items"]["preferences"]["median_ms"] == 120.0
    assert res.metrics["items"]["about"]["median_ms"] == 45.0


def test_s3_subdivision_check_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(
        s3_slice.dapp, "trigger_subdivision_check",
        lambda pid, accept_warning=False, timeout_s=15.0: {
            "dialog_triggered": True,
            "dialog_title": "Warning",
            "dialog_body": "Mesh will exceed 1000000 triangles",
            "duration_ms": 88.5,
            "action": "no:wx_ctrl_id_5104_lclick",
            "menu_item": "细分网格",
        },
    )
    ctx = ScenarioContext(
        store=RunStore(tmp_path / "runs"),
        settings=get_settings(),
        four_elements=scenario_four_elements("S3"),
        params={"pid": 99, "subdivision_check": True},
    )
    res = s3_slice.S3Slice().execute(ctx)
    assert res.ok and res.metrics["dialog_triggered"] is True
    assert res.duration_ms == 88.5


# ------------------------------------------------------------------ 7. S5 / S7_LS 去 OCR + GPU CSV 解析


def test_s5_and_s7_ls_use_zero_ocr_slice_plate_and_gpu_csv_parse(monkeypatch, tmp_path):
    """S5Compute / S7LongStability 不再调用 legacy trigger_slice / wait_slice_done，且能解析 typeperf CSV。"""
    csv_p = tmp_path / "gpu_samples.csv"
    csv_p.write_text(
        '"(PDH-CSV 4.0)","\\\\PC\\GPU Engine(pid_1_3D)\\Utilization Percentage","\\\\PC\\GPU Engine(pid_1_Copy)\\Utilization Percentage"\n'
        '"12/03/2026 12:00:00.000","12.5","2.5"\n'
        '"12/03/2026 12:00:01.000","25.0","5.0"\n',
        encoding="utf-8",
    )
    gpu_sum = s5_resource._parse_gpu_csv(csv_p)
    assert gpu_sum == {"n": 2, "engine_columns": 2, "gpu_util_mean_pct": 22.5, "gpu_util_peak_pct": 30.0}

    sample = tmp_path / "m7.3mf"
    sample.write_bytes(b"PK\x03\x04")

    def _forbid(*_a, **_kw):
        raise AssertionError("legacy OCR trigger_slice/wait_slice_done must not be called")

    monkeypatch.setattr(s5_resource.dapp, "trigger_slice", _forbid)
    monkeypatch.setattr(s5_resource.dapp, "wait_slice_done", _forbid)
    monkeypatch.setattr(s5_resource.dapp, "launch", lambda *a, **kw: SimpleNamespace(pid=7777))
    monkeypatch.setattr(s5_resource.dapp, "load_model", lambda *a, **kw: {"t_start": 1.0, "t_end": 2.0})
    monkeypatch.setattr(s5_resource.dapp, "quit_orca", lambda *a, **kw: "graceful")
    monkeypatch.setattr(
        s5_resource.dapp, "slice_plate",
        lambda pid, timeout_s=900: {"t_start": 10.0, "t_end": 14.5, "evidence": "win32_action_btn_enabled"},
    )
    monkeypatch.setattr(s5_resource, "_start_gpu_sampler", lambda _s, _p: None)
    monkeypatch.setattr(s5_resource.ProcessSampler, "start", lambda self: None)
    monkeypatch.setattr(s5_resource.ProcessSampler, "stop", lambda self: [])
    monkeypatch.setattr(s5_resource.ProcessSampler, "save", lambda self, _p: None)

    res5 = s5_resource.S5Compute().execute(ScenarioContext(
        store=RunStore(tmp_path / "runs"),
        settings=get_settings(),
        four_elements=scenario_four_elements("S5_COMPUTE"),
        params={"model": str(sample)},
    ))
    assert res5.ok and res5.duration_ms == 4500.0
    assert res5.metrics["end_evidence"] == "win32_action_btn_enabled"

    monkeypatch.setattr(s7_long_stability.dapp, "goto_prepare_tab", lambda pid: None)
    monkeypatch.setattr(s7_long_stability.dapp, "nudge_layer_height", lambda pid, v: v)
    monkeypatch.setattr(s7_long_stability, "_mem_mb", lambda pid: (1200.0, 1400.0))
    res7 = s7_long_stability.S7LongStability().execute(ScenarioContext(
        store=RunStore(tmp_path / "runs"),
        settings=get_settings(),
        four_elements=scenario_four_elements("S7_LS"),
        params={"model": str(sample), "cycles": 2, "settle_s": 0.0, "min_slice_ms": 1000.0},
    ))
    assert res7.ok and res7.metrics["cycles"] == 2
    assert res7.metrics["end_evidences"] == ["win32_action_btn_enabled", "win32_action_btn_enabled"]
