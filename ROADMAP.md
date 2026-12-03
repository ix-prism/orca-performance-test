# 后续计划（2026-12-02）

> 现状：main 已合入 `fix/p0-env-compat`（L1 零插装套件、8% 判退规则、100 模型纯 Win32 GUI 基线 runner、A/B 对比工具）。
> 基线管理（create / promote / compare / retest）、ETW Present 帧源、日志锚点启动口径、模型仓库
> [ix-prism/3mf-test-models](https://github.com/ix-prism/3mf-test-models) 已就绪。
> bridge 相关的拆分与功能规划暂缓，见 orca-misc《性能测试后续规划_暂缓项》《orca-test-bridge_采用优劣势评估》。

## P0：基线 v1 落地（发布包）

| # | 事项 | 说明 / 完成标准 |
|---|---|---|
| 1 | **合并两套 GUI 驱动**（✅ 2026-12-02 完成，见下） | `scripts/run_gui_baseline_100.py` 的纯 Win32 HWND + PrintWindow 状态机（零 OCR 计时）与预设处理（原生 U1 工程原样测；Bambu 工程只替换临时副本的 `project_settings.config` 为展平的 U1 0.20mm Standard，标 `u1_normalized`）并入引擎的 S2/S3/S4，取代 OCR 终点与下拉切换工艺（X99 150% 缩放下工艺下拉弹层出不来，S3/S4 预置失败）。完成标准：S2/S3/S4 都走引擎、产出 run 目录，能被 `baseline create/compare` 直接消费 |
| 2 | **统一判退口径** | `settings.yaml` 时间红线已改为 8%（规范 P0 门槛），黄线 5%；`stats.verdict.check_l1_regression`（8% + 切片 2×基线极差）与 `report/compare.py` 三层判定、`scripts/compare_gui_baselines.py` 收敛到同一套判定函数，避免同一数据三处结论不一致 |
| 3 | ~~**模型来源统一到模型仓库**~~ | ✅ 2026-12-03：100 个真实用例全部入模型仓库 `real/`（2.4GB，>50MB 的 5 个走 LFS），`export_cases.yaml` 改为 `source: models_repo`；GUI 批量、CLI 批量、`suite --case-set export` 都经 `config.case_path()` 按用例 ID 取文件（旧目录按原文件名仍可用 `--models-dir`），100 例 sha256 全部吻合 |
| 4 | ~~**M8 STEP 导入**~~ | ✅ 2026-12-03：新增 `click_wx_dialog_button` 按固定控件 ID `wxID_OK=5100` 对自绘 `Widgets/Button`（`wxWindowNR`）发送客户区 `WM_LBUTTONDOWN/UP`（兜底按钮 `VK_RETURN`），v2.4.2 便携包隔离桌面实测通过（`step_param_dialog=True`，`3.02s`） |
| 5 | **X99 采集 v1** | v2.4.2 portable（GitHub Releases，签名有效）：S1 已有 10 轮（T_ready 中位 13.20s，CV 0.4%）；补 S2（M1–M7、MB）/ S3（M2、M3、M4、M7）/ S4（M2、M7）各 n=10 → `baseline create --tier v1` → 评审 → `promote` |
| 6 | **主力机设备基线** | 方案主基线设备是 pt_work_pc / DESKTOP-HRD69UA（X99 为远程参考机，数据单列）：在主力机按同一流程建 v1；DESKTOP-HRD69UA 指纹待真机登记 |
| 7 | **执行机环境** | 正式采集前：高性能电源（suite 前后切换并恢复）、Defender 白名单、`settings.yaml` 填 `channel` / `install_method`、`run.bat golden` 用被测包重建 |

### P0-1 完成情况（2026-12-02）

- 共用驱动 `src/orca_perf/driver/win32gui.py`：窗口消息点击、PrintWindow 截图、弹窗扫描（错误早停）、S2 打开工程 / 加载完成状态机、S3 切片状态机（自动重试一次）、S4 split button 导出；`run_gui_baseline_100.py` 改为调用它（脚本由 2026 行减到约 1330 行）。
- 预置策略 `src/orca_perf/core/project_norm.py`（由 `run_export_cli.py` 移入）：原生 Snapmaker 工程原样；第三方机型工程用 U1 标准化副本；`ensure_printer` 下拉切换不再走默认路径。
- 引擎 S2 / S3 / S4 全部改用共用驱动，OCR 不再参与计时终点；导入以「标题变为新文件名」为终点（比旧的静止 1s 兜底早结束 0.1–0.2s 的误差消除）。
- 已知差异：本机（175% 缩放）顶栏「文件」不响应消息点击，唤起文件对话框自动退回 Ctrl+O（需可交互桌面）；计时从点「打开」开始，不受影响。
- **X99 真机验证（2026-12-02，v2.4.2 portable，150%）**：S2（P_cube / M1 / MB）、S3（P_cube / M2 / MB）、S4（P_cube / M2）各 1 轮 8/8 通过，`baseline create` 直接消费。验证中修了三处：
  - 系统文件对话框的「打开 / 保存」不响应 PostMessage 点击（对话框不关）→ `press_dialog_button`：SendMessageTimeout 同步点击，2s 未关且未被提示框挡住时补 BM_CLICK，计时起点改为生效的那次点击；
  - 顶栏「文件」消息点击在 X99 同样无效 → 同进程失败一次后直接走 Ctrl+O（省掉每轮约 16s 空试）；
  - 在 SSH / Session 0 下 suite 会按「锁屏」空等 60 分钟 → `wait_unlocked` 在 Session 0 直接返回失败；对应单测打桩。
- **合入 86f15e4 后 X99 复验（同日）**：golden 重建（含 `show_memory_usage_warning: false`）后同一组 8/8 通过，耗时与首轮一致（S2 P_cube / M1 / MB 1.48 / 3.47 / 14.44s，S3 P_cube / M2 / MB 0.68 / 11.65 / 39.37s，S4 P_cube / M2 0.35 / 0.34s；终点依据均为控件状态机，S3 无重试）。
  - **顶栏「文件」菜单仍不可用**：86f15e4 的 `ensure_maximized` 已生效（主窗最大化），但消息点击依旧唤不出菜单，仍靠 Ctrl+O 兜底（需可交互桌面、前台）。`_MENU_BROKEN` 保留；纯消息唤起对话框留作后续（可考虑直接对主窗发 Ctrl+O 的 WM_KEYDOWN 或走 bridge）。
  - **内存预警框**：默认按钮是「否，停止」（`wxNO_DEFAULT`），兜底不再按回车，改发 IDYES（TDM_CLICK_BUTTON + WM_COMMAND）。
  - **关闭内存预警的代价**：Orca 源码（`Plater.cpp`）中 `show_memory_usage_warning=false` 会同时关闭切片期内存守护，低内存时不弹窗、可能直接崩溃。好处是不会因弹窗选「继续」而跳过刀路预览、改变被测路径，作为基线口径可接受；内存吃紧的大模型（如 M4）失败需按崩溃归因，不视为驱动问题。
- **口径变化提醒**：原生工程现在按工程自带工艺切片（如 M2 = GC078 带「0.20mm High Quality」），旧引擎会切到 0.20mm Standard；加上 M1–M7 已从程序化样本换成模型仓库的真实工程，12-01 及以前的 X99 S2/S3 数据与现在不可比，v1 一律按新口径采集。
- **预设核对与后处理脚本屏蔽（2026-12-02，参考社区 PrusaSlicer MCP 的「verified slicing」）**：S4 导出后读 G-code 末尾配置块，工程声明的系统预设 id 必须一致、改过的参数 + 关键参数逐项一致、`post_process` 必须为空（引擎 S4 / GUI runner / CLI 脚本三处）；原生工程带 `post_process` 时用清空副本。作者自建预设（如 GC042 `0.20 Standard`）在执行机上会按父预设 + 修改载入，只核参数不核 id。X99 v2.4.2 实测 P_cube / M1 / M2 / MB 4/4 通过。

## P1：稳定性与覆盖

| # | 事项 | 说明 |
|---|---|---|
| 8 | 无人值守锁屏 | X99 冒烟中途锁屏一次（原因未明，安全审计未开）；suite 已能暂停等待解锁，仍需查清来源（GameViewer 断开锁定？）并在执行机关闭 |
| 9 | ~~导入完成判定去 OCR~~ | ✅ 随 P0-1 完成：改为控件状态机（进度窗消失 / 标题变为新文件名），轮询 150ms，零 OCR |
| 10 | S7 帧时间基线 | `fps-suite` rotate/pan/zoom 各 n=10（X99 自动走 ETW Present 帧源）；基线只与同帧源比较 |
| 11 | ~~统一 preset 文件~~ | ✅ 2026-12-03：`export_preset.py` 改为从被测包 resources（或 `--profiles`）读取；以正式版 v2.4.2（预设包 02.03.09.00）冻结到模型仓库 `presets/`，`samples.yaml` 用 `repo_path` 登记 sha256（原登记值来自旧版本，已过期） |
| 12 | 样本补全 | ✅ M5 → 真实工程 GC072（新天鹅堡：薄壁尖塔 / 悬垂拱桥 / 细小孤岛，按「每面刀路段数」从 100 例筛出），原程序化样本改为 `M5_gen`；✅ M6 主测第 1 盘、最重第 18 盘；✅ M9：正式版 v2.4.2 命令行切 M4（GC002）第 1 盘得到 121.6MB / 441 万运动段的 G-code，xz 压缩后 17.1MB 入模型仓库 `derived/`（`scripts/gen_m9_gcode.py`），使用时自动解压到 `data/cache/samples/` 并校验；✅ MB 换成新机型工程：模型仓库新增 26 个 MakerWorld P3C / H3C 工程（GC101–GC126，Bambu Studio 2.09），MB 由 P1S 的 GC004 换成 P3C 的 GC119「英招·巡天」（26 盘 / 111 件 / 15 耗材 / 1011 万面，176MB；本机 CLI：原样切片报参数错误，U1 标准化后第 1 盘 15s / 2.4GB），GC004 保留为 `MB_P1S`。**待测试机 GUI 验证 S2 / S3** |
| 13 | 飞书基线表 | 基线文件 schema 2 的身份字段（指纹、build_id、渠道、评审人）目前并入「备注」；表结构补列后改为独立字段 |

## 暂缓（不在本仓库近期范围）

- 测试包拆分为「发布包黑盒 / bridge 插装」两部分、bridge 功能规划（坐标查询、完成判定接口、trace span 扩充、trace-only 构建等）——见 orca-misc。
- computer-use 类方案（如 cua）不进入测量层。

## P1 纯 Win32 / wx GUI 自动化扩展完成情况（2026-12-03）

围绕「未插装正式发布包完成剩余 S2–S7 测试场景」已完成以下能力（源码依据与用法见 [docs/GUI_WIN32_AUTOMATION.md](docs/GUI_WIN32_AUTOMATION.md)）：

- **顶栏原生弹出菜单引擎（解决 `_MENU_BROKEN`）**：基于 `BBLTopbar.cpp` / `MainFrame.cpp` 源码验证，在 `src/orca_perf/driver/win32gui.py` 实现 `SetCursorPos` + 非阻塞 `WM_LBUTTONDOWN/UP` + `#32768` + `MN_GETHMENU` + 递归 `GetMenuItemInfoW` + `WM_COMMAND(wID)`（含 `OnMenuClose` 光标避让与 DPI 缩放适配、zh_CN/en_US 双语匹配）。
- **M8 `StepMeshDialog` 确认修复**：新增 `click_wx_dialog_button` 按固定控件 ID `wxID_OK=5100` 向自绘 `Widgets/Button` (`wxWindowNR`) 发客户区 `WM_LBUTTONDOWN/UP`（兜底按钮 `VK_RETURN`），取代 `BM_CLICK` 与纯文本匹配。
- **S4 多格式导出 + 写盘吞吐**：新增 `3mf_normal`（`Save Project as` / `Ctrl+Shift+S`）、`3mf_compact`（`Export Generic 3MF`）、`stl`（`Export all objects as one STL`）导出与产物结构校验，CLI `suite`/`run` 支持 `--format`，并统一输出 `export_mb_s`。
- **S3 `Slice all` / M4 百万面细分弹窗 / 3MF 参数扫描工厂**：支持主工具栏 `Slice all（切片所有盘）` 模式切换；支持 3D 画布右击上下文菜单触发 `细分网格 / Subdivision mesh` 并检测/操作 >100 万面 `WarningDialog`（`WXID_YES/NO`）；`core/project_norm.py` 新增 `S3_SWEEP_PRESETS`、`make_param_variant_3mf` 与 `build_sweep_variants` 生成带预设核对的变体 3MF（含树状支撑 `tree(auto)`）。
- **S6 UI 对话框响应场景**：新增 `src/orca_perf/scenarios/s6_dialogs.py` 并在 `scenarios/__init__.py` 注册 `"S6"`，测量偏好设置 / 关于 / 校准弹窗首帧可见+可用延迟并自动关闭。
- **S5 / S7_LS 去 OCR 化与 GPU 采样接入**：`S5_COMPUTE`、`S5_GRADIENT`、`S5_CORES` 与 `S7_LS` 全部迁移至零 OCR `dapp.slice_plate`；`S5_IDLE` / `S5_RENDER` / `S5_COMPUTE` 接入 `GpuEngineSampler` (`typeperf`) CSV 采集与解析汇总。
