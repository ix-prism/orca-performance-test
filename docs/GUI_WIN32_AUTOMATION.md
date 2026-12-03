# Snapmaker Orca 纯 Win32 / wxMSW GUI 自动化实现指南

> 适用范围：未插装的 **Snapmaker Orca 正式发布包 / 便携包（Windows）**。  
> 本文基于对 `OrcaSlicer/src/slic3r/GUI/` 源码、`localization/i18n/zh_CN/Snapmaker_Orca_zh_CN.po`、以及 `ref-orca-blackbox` 实测经验的源码级核验，记录所有已在 `orca-performance-test-fork` 落地的纯 GUI 自动化控件通道、零 OCR 终点判定机制、3MF 参数覆盖工厂与性能账本回填映射。

---

## 1. 源码级控件边界矩阵（UIA vs Win32 vs 自绘）

| UI 组件 / 对话框 | 源码位置 | Win32 类名 / 内部机制 | 自动化可行通道 | 禁忌 / 已知陷阱 |
|---|---|---|---|---|
| **顶栏工具条 (`BBLTopbar`)** | `BBLTopbar.cpp:195-270, 618-698` | `wxAuiToolBar`（单子 HWND 整条绘制，内部按钮无独立 HWND）；点击前用 `::wxGetMousePosition()` 命中工具 | **`SetCursorPos` + 非阻塞 `WM_LBUTTONDOWN/UP` → `#32768` → `MN_GETHMENU` → `WM_COMMAND(wID)`** | ① 不先移动物理光标会被当作标题栏拖拽；② `TrackPopupMenu` 模态阻塞，不能用无超时 `SendMessageW`；③ 关闭菜单前须把光标移离顶栏以防 `OnMenuClose` 置 `m_skip_popup_*_menu` |
| **系统弹出菜单 (`wxMenu`)** | `MainFrame.cpp:2605-2685, 3035-3160` | 原生 Win32 `#32768` 窗口，后台挂载真实 `HMENU`（含多级子菜单、`wxNewId` 动态 ID） | **`GetMenuItemCount` + `GetMenuStringW` + `GetMenuItemInfoW(MIIM_ID \| MIIM_SUBMENU)`**，再向主窗口发 `WM_COMMAND(wID)` | 切勿靠盲按 `VK_DOWN`（不同语言/状态下动态启用项数变化），且不必展开子菜单窗口即可直取子菜单 `wID` |
| **自定义对话框按钮 (`DialogButtons` / `Widgets/Button`)** | `Widgets/DialogButtons.hpp:54-59`, `Widgets/Button.cpp:345-409`, `StepMeshDialog.cpp:75,265` | `wxWindowNR` 自绘按钮；**标准控件 ID 固定**：`wxID_OK=5100`, `wxID_CANCEL=5101`, `wxID_APPLY=5102`, `wxID_YES=5103`, `wxID_NO=5104` | **`GetDlgCtrlID(child) == std_id`（跨语言零文本依赖）+ 客户区中心 `WM_LBUTTONDOWN/UP`，兜底向按钮 HWND 发 `VK_RETURN`** | 原生 `BM_CLICK` 对 `wxWindowNR` 无效；回车对无焦点的 `StepMeshDialog` 顶层窗口无效，必须发到按钮本身 HWND |
| **切片按钮 Split Button (`m_slice_btn` / `m_slice_option_btn`)** | `MainFrame.cpp:1765-1876` | 主按钮（`切片单盘`/`Slice plate` 或 `切片所有盘`/`Slice all`）+ 左侧 `14px` 下拉按钮 → 弹出 `"panel"` | `find_slice_and_opt()` 定位 + `switch_slice_mode("plate" \| "all")`；切片完成通过主操作按钮与切片按钮的 **`IsWindowEnabled` 翻转（50ms 轮询）** | 注意中文 PO 中 `Slice all` 译文为 **「切片所有盘」**（`Snapmaker_Orca_zh_CN.po:4270`） |
| **打印/导出 Split Button (`m_print_btn` / `m_print_option_btn`)** | `MainFrame.cpp` + `win32gui.py` | 主按钮（`打印`/`导出G-code文件`）+ 左侧下拉按钮 → `"panel"` | `switch_to_export_gcode()` + `#32770` 另存对话框（`PressDialogButton` 先 `SendMessageTimeout` 同步点击，未关闭则 `BM_CLICK`） | 仅靠 `PostMessage` 点原生 `#32770`「打开/保存」按钮在高 DPI/隔离桌面可能被吞 |
| **3D 画布 (`GLCanvas3D`)** | `GLCanvas3D.cpp:5169-5212` | OpenGL 视口，`WM_RBUTTONDOWN/UP` 弹出对象上下文 `#32768` 菜单 | ① 右击后同样走 `MN_GETHMENU` + `WM_COMMAND` 触发 `细分网格 / Subdivision mesh`；② Gizmo 支持 `L/M/R/S/F/C/P/U/H` | 需要先从 `dropdown -> Edit -> Select All`（或 `Ctrl+A`）选中目标对象 |
| **左侧工艺参数面板 (`OG_CustomCtrl`)** | `OptionsGroup.cpp:289` | 全自绘面板，UIA 与 Win32 均不可见内部控件树 | **不走 GUI OCR 点击**：通过 `core/project_norm.py` 直接生成仅修改 `Metadata/project_settings.config` 的 `.3mf` 副本，导出 G-code 后由 `gcode_check.verify_presets` 核验参数 | 例外：`S7_LS` 长稳的 `层高` SpinCtrl 可见（`nudge_layer_height`），其余复选框/下拉（如树状支撑）严禁依赖 OCR 扫描 |
| **通用标准对话框 (`#32770`)** | 偏好设置 / 关于 / 校准 / 文件读写框 | 原生 `#32770` 或顶层模态 `wxDialog` | `IsWindowVisible` + `IsWindowEnabled` 判定首帧可交互，关闭走 `click_wx_dialog_button(WXID_CANCEL)` 兜底 `WM_CLOSE` | 主窗口或 `"panel"`、`"#32768"` 需过滤 |
| **外部文件拖拽 (`PlaterDropTarget`)** | `Plater.cpp:10075` | OLE `RegisterDragDrop` / `IDropTarget` | 仅可作为后续真实桌面交互补充，无法用 `WM_DROPFILES` 消息注入伪造 | `WM_DROPFILES` 对 `IDropTarget` 无效 |

---

## 2. 核心修复与架构机制

### 2.1 `BBLTopbar` 原生菜单驱动（解决 `_MENU_BROKEN` 根因）

此前 `win32gui._open_dialog_via_menu` 在本机（175%）与 X99（150%）屡次失败，根因已在 `OrcaSlicer/src/slic3r/GUI/BBLTopbar.cpp:618-625` 确认：

```cpp
void BBLTopbar::OnMouseLeftDown(wxMouseEvent& event) {
    wxPoint mouse_pos = ::wxGetMousePosition(); // 直接读取物理光标！忽略 message lParam
    if (FindToolByCurrentPosition() == NULL ...) {
        // 被当成窗口标题栏拖拽，直接 return
    }
}
```

升级后的 `src/orca_perf/driver/win32gui.py` 流程：

1. **窗口内精确定位顶栏**（`find_topbar_hwnd`）：限定 `top >= frame.top` 且 `bottom <= frame.top + int(120 * scale)`、`width >= 400`，屏蔽滚出顶部的左侧面板行控件。
2. **DPI 自适应探测 + `post_click` 投递**（`open_topbar_menu`）：按 `_dpi_scale(main_hwnd)` 缩放 `file` / `dropdown` / `calibration` 三组偏移并缓存命中值，尝试 `u32.SetCursorPos(sx, sy)` 后通过 `post_click(tb_hwnd, sx_off, cy)` 发送 **`WM_MOUSEMOVE` + `PostMessageW(WM_LBUTTONDOWN/UP)`**（实测 `wxAuiToolBar` 在缺少 `WM_MOUSEMOVE` 的同步 `SendMessage` 下会忽略点击，而 `post_click` 即使在 `fg=0` 的隔离桌面 `exebox` 会话下也可稳定弹出全部 3 组 `#32768` 菜单；`load_model(via="import")` 亦已优先切至 `File -> 导入 -> 3MF/STL/STEP` 原生菜单，免除 `Ctrl+I` 对前台与 `SendInput` 的强依赖）。
3. **规避 `OnMenuClose` 状态机粘连**：若菜单刚在相同位置关闭，`BBLTopbar` 会设置 `m_skip_popup_*_menu = true`；因此在 `close_menu_windows(..., park_xy=...)` 中先将光标移出顶栏再发送 `WM_CANCELMODE` + `VK_ESCAPE`，且点击探测若首次未弹出会自动补点一次清除跳过标志。
4. **HMENU 递归树解析与命令派发**（`read_menu_tree` + `find_menu_item_id` + `invoke_topbar_command`）：向 `#32768` 发 `MN_GETHMENU (0x01E1)`，通过 `GetMenuItemInfoW(MIIM_ID | MIIM_SUBMENU)` 递归获取全量中/英文菜单与子菜单的动态 `wID`，直接向主窗派发 `SendMessageTimeoutW(main_hwnd, WM_COMMAND, wID, 0)`。

### 2.2 `StepMeshDialog` 确认修复（解锁 M8 STEP 加载）

`src/orca_perf/driver/app.py` 中的 `confirm_step_import_dialog` 已改为调用 `win32gui.click_wx_dialog_button(dlg, std_id=WXID_OK, fallback_labels=("确认", "确定", "OK"))`：
- 先用 `GetDlgCtrlID(child) == 5100`（`wxID_OK`）精确定位自绘 `Widgets/Button`（`wxWindowNR`），完全不受 zh_CN/en_US 语言差异影响；
- 依次尝试客户区中心 `WM_MOUSEMOVE + WM_LBUTTONDOWN + WM_LBUTTONUP` → 向按钮 HWND 发 `WM_KEYDOWN/UP(VK_RETURN)` → 向对话框发 `WM_COMMAND(5100)`，直到窗口关闭，否则返回 `"stuck"` 明确拒收本轮。

### 2.3 S3 参数正交扫描 & 树状支撑 3MF 工厂（零 OCR 预设变体）

为绕开自绘左侧面板 `OG_CustomCtrl` 的 UIA 盲区，`src/orca_perf/core/project_norm.py` 新增：
- 预设矩阵 `S3_SWEEP_PRESETS`：
  - `baseline_020`（`layer_height=0.2`, `wall_loops=2`, `sparse_infill_density=15%`, `enable_support=0`）
  - `layer_012` / `layer_028`（层高扫描）
  - `walls_4`（墙层扫描）
  - `infill_10` / `infill_40`（填充密度扫描）
  - `support_none` / `support_normal` (`normal(auto)`) / `support_tree` (`tree(auto)`)（树状支撑对比）
- `make_param_variant_3mf(src_3mf, dst_3mf, overrides, exe_path=..., base_u1_cfg=...)` 与 `build_sweep_variants(...)`：
  - 不修改原样本 `src_3mf`；
  - 对非 Snapmaker 工程或无工程配置的裸 3MF 先做 U1 标准化（热床重居中 + 4 槽挤出机映射），再写入 `overrides`；
  - 强制清空 `post_process=[]` 并将覆盖键同步写入 `different_settings_to_system[0]`，使切片导出后的 `gcode_check.verify_presets` 自动校验所有参数是否真正被切片引擎采纳。

---

## 3. 各场景入口与 CLI 用法

> 运行以下 CLI 时确保工作目录在 `E:\snaporca\orca性能测试\orca-performance-test-fork`，且环境已就绪（或用 `--exe <path>` 指定被测包）。

1. **S2 M8 STEP 加载**（自动经 `click_wx_dialog_button(5100)` 确认 `StepMeshDialog`）：
   ```powershell
   python -m orca_perf.cli suite --scenario S2 --samples M8 --repeat 5 --exe <snapmaker-orca.exe>
   ```

2. **S3 单盘 / 全盘（M6 `Slice all`）/ M4 百万面细分弹窗**：
   - 单盘切片（默认）：
     ```powershell
     python -m orca_perf.cli run --scenario S3 --model <sample.3mf>
     ```
   - M6 多盘全盘切片（`Slice all / 切片所有盘`）：
     ```powershell
     python -m orca_perf.cli run --scenario S3 --model <M6.3mf> --param slice_all=1
     ```
   - M4 细分网格 >100 万面弹窗验证（右击上下文菜单 → `MN_GETHMENU` → `WarningDialog`）：
     ```powershell
     python -m orca_perf.cli run --scenario S3 --model <M4.3mf> --param subdivision_check=1
     ```
   - S3 参数正交扫描 / 树状支撑对比变体生成与批量切片：
     ```python
     from pathlib import Path
     from orca_perf.core.project_norm import build_sweep_variants
     variants = build_sweep_variants(Path("M2.3mf"), Path("data/cache/work/sweep"), exe_path="<snapmaker-orca.exe>")
     # 将 [v["path"] for v in variants] 传给 suite --scenario S3 --models ... 或 S4 --format gcode 校验预设
     ```

3. **S4 多格式导出（均记录 `size_mb` 与 `export_mb_s` 写盘吞吐）**：
   - 纯 `*.gcode`（默认，含 `gcode_check` 与预设核对）：
     ```powershell
     python -m orca_perf.cli run --scenario S4 --model <sample.3mf> --format gcode
     ```
   - 3MF 常规另存（`File -> Save Project as` / `Ctrl+Shift+S`，校验含 `Metadata/project_settings.config`）：
     ```powershell
     python -m orca_perf.cli run --scenario S4 --model <sample.3mf> --format 3mf_normal
     ```
   - 3MF 精简通用（`File -> Export -> Export Generic 3MF`，校验 ZIP + `.model`）：
     ```powershell
     python -m orca_perf.cli run --scenario S4 --model <sample.3mf> --format 3mf_compact
     ```
   - STL 导出（`File -> Export -> Export all objects as one STL`，校验 ASCII/二进制 STL 头与三角面长度）：
     ```powershell
     python -m orca_perf.cli run --scenario S4 --model <sample.3mf> --format stl
     ```

4. **S6 高频 UI 对话框响应（首帧可见 + `IsWindowEnabled`，自动测后关闭）**：
   - 默认遍历 `preferences,about,calib_temp,calib_pa` 各 10 次（`scenarios/s6_dialogs.py`，`scenarios/REGISTRY["S6"]`）：
     ```powershell
     python -m orca_perf.cli run --scenario S6 --param repeat=10 --param dialogs=preferences,about,calib_temp,calib_pa
     ```
   - **真机实测关键细节（2026-12-03）**：
     - 派发命令使用非阻塞 `PostMessageW(main_hwnd, WM_COMMAND, wID, 0)`（不能用 `SendMessageTimeout(2000ms)`，否则模态 `ShowModal()` 阻塞会导致每个对话框耗时虚增 +2000ms）；
     - 窗口差集快照 `before_hwnds` 仅记录触发前**可见**窗口（`Temp_Calibration_Dlg` / `PA_Calibration_Dlg` 在 `MainFrame.cpp:3057` 为单例缓存指针，关闭后仅隐藏不销毁，否则第 2 次打开会被误跳过）；
     - 关闭弹窗统一优先发 `PostMessageW(dlg_hwnd, WM_CLOSE, 0, 0)`（仅在未关闭时尝试 `WXID_CANCEL`，**严禁点击 OK**，以免触发温度塔/PA 校准生成动作），并过滤同进程 `UAC_InputIndicatorOverlayWnd` / `MSCTFIME UI` 系统覆盖窗。

5. **S5 与 S7_LS 零 OCR 迁移 + GPU 采样**：
   - `S5_COMPUTE` / `S5_GRADIENT` / `S5_CORES` 与 `S7_LS` 已从旧 `trigger_slice + OCR wait_slice_done` 迁移至纯 Win32 `dapp.slice_plate`（`50ms` HWND 状态机）。
   - 当 `config/settings.yaml` 中 `sampling.gpu_enabled: true` 时，`S5_IDLE` / `S5_RENDER` / `S5_COMPUTE` 会自动启停 `GpuEngineSampler`（`typeperf`），并将解析后的 `gpu_sampling`（`gpu_util_mean_pct` / `gpu_util_peak_pct`）写入 `result.json`。

---

## 4. 与 `perf_store.py` 固定 30 槽位回填映射

| 场景 / 用途 | 对应 `perf_store` 固定槽位 | 核心回填字段 | CLI 回填示例 |
|---|---|---|---|
| S2 M8 STEP | `S2.step_m8` | `n`, `median_s`, `step_dialog_ms`, `deviation` | `python scripts/perf_store.py merge-slot --build-id <id> --slot S2.step_m8 --patch '{...}' --rebuild-dashboard` |
| S3 树状支撑 | `S3.tree_support` | `median_s`, `tree_support_ms` | `... --slot S3.tree_support --patch '{"median_s": ..., "tree_support_ms": ...}'` |
| S3 M6 全盘 | `S3.multi_plate_all` | `sample`, `plates`, `duration_s` | `... --slot S3.multi_plate_all --patch '{"sample": "M6", "plates": 3, "duration_s": ...}'` |
| S3 M4 细分弹窗 | `S3.m4_subdivision` | `dialog_triggered`, `duration_s` | `... --slot S3.m4_subdivision --patch '{"dialog_triggered": true, "duration_s": ...}'` |
| S3 正交扫描 | `S3.param_sweep` | `matrix` | `... --slot S3.param_sweep --json-file sweep_matrix.json` |
| S4 常规 3MF | `S4.export_3mf_normal` | `median_s`, `size_mb` | `... --slot S4.export_3mf_normal --patch '{"median_s": ..., "size_mb": ...}'` |
| S4 精简 3MF | `S4.export_3mf_compact` | `median_s`, `size_mb` | `... --slot S4.export_3mf_compact --patch '{"median_s": ..., "size_mb": ...}'` |
| S4 STL | `S4.export_stl` | `median_s`, `size_mb` | `... --slot S4.export_stl --patch '{"median_s": ..., "size_mb": ...}'` |
| S5 闲置/渲染/计算 | `S5.idle_10min` / `S5.render_5min` / `S5.compute_m7` | `gpu_util_pct`, `private_steady_mb`, `private_peak_mb`, `threads_peak`, `handles_peak` | `... --slot S5.render_5min --patch '{...}'` |
| S6 对话框响应 | `S6.dialogs` | `repeat`, `items` | `... --slot S6.dialogs --json-file s6_result.json` |
| S7 长稳 | `S7.long_stability` | `cycles`, `mem_slope_mb_per_cycle`, `dur_slope_ms_per_cycle`, `leak_suspect` | `... --slot S7.long_stability --json-file s7_ls_result.json` |

---

## 5. 客观边界与不可纯消息化的场景

以下能力受 Windows/wxMSW 架构限制，不在「纯消息、不占物理光标/桌面」假设内：
1. **顶栏物理光标约束**：`BBLTopbar::OnMouseLeftDown` 调用 `::wxGetMousePosition()`，因此 `SetCursorPos` 需要已登录且未锁屏的交互式桌面会话（无法在 Session 0 / 锁屏状态执行）。
2. **文件拖拽 (`S2.drag`)**：`PlaterDropTarget` 基于 OLE `RegisterDragDrop` / `IDropTarget`，不响应 `WM_DROPFILES`；若需严格测拖拽路径，需在交互桌面执行真实 OLE 拖放或另做交互式桌面脚本。
3. **自绘参数行精细交互与视角渲染**：`OG_CustomCtrl`（左面板高级字段）继续由 3MF `project_settings.config` 注入取代；`S5_RENDER` / `S7_FPS` 需要真实 DWM/GPU 合成桌面与 `PresentMon`/ETW。

---

## 6. 离线单测与校验

```powershell
$env:PYTHONPATH = 'E:\snaporca\orca性能测试\orca-performance-test-fork\src'
& 'E:\snaporca\orca性能测试\orca-performance-test\.venv\Scripts\pytest.exe' 'E:\snaporca\orca性能测试\orca-performance-test-fork\tests' -q
python scripts/perf_store.py validate
```

所有 Win32 驱动与菜单单测（`tests/test_win32_gui_automation.py`）均通过 Mock `win32gui.u32` 与 pywinauto 句柄完成，**不会向宿主机桌面注入真实鼠标/键盘事件**。

### 6.1 真机最小测试集验证记录（2026-12-03，v2.4.2 portable，隔离桌面 `fg=0`）

| 场景 | 样本 / 格式 | 结果 | 实测耗时 | 关键证据 |
|---|---|---|---:|---|
| S1 | 热启动（`n=1`） | PASS | `27,914.7 ms` | 双里程碑可见/可交互 |
| S2 | `P_cube` / `M1` / `M8 (STEP)` | 3/3 PASS | `1,737.9` / `4,543.3` / `3,017.6 ms` | `File -> 导入`/`打开项目` 原生菜单；M8 `step_param_dialog=True` (`wxID_OK=5100`) |
| S3 | `P_cube` / `M1` | 2/2 PASS | `702.4` / `7,875.4 ms` | `win32_action_btn_enabled` |
| S4 | `P_cube` (`gcode` / `3mf_normal` / `3mf_compact` / `stl`) | 4/4 PASS | `540.4` / `633.6` / `524.3` / `305.0 ms` | G-code 刀路+预设核对、3MF ZIP/配置校验、二进制 STL 面数校验 |
| S6 | `preferences` / `about` / `calib_temp` / `calib_pa` (`×2`) | PASS | 中位 `1632.0` / `216.8` / `155.1` / `227.2 ms` | `win32_dialog_visible_enabled`，`WM_CLOSE` 自动清理 |
