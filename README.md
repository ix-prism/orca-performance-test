# Snapmaker Orca 性能测试框架（Windows）

基于《Snapmaker Orca 性能测试方案（Windows 基线建设）》的 Python 自动化工程：
一条命令完成"启动 → 加载 → 切片 → 导出 → 资源采样 → 基线对比"，全部数据可回溯。

```bash
cd D:\ruanjian\code\workCode\orca-performance-test
pip install -e .          # 或 pip install -r requirements.txt（之后用 run.bat 免设 PYTHONPATH）

run.bat precheck                     # 1. 环境自检（锁屏/内存/电源/残留进程）
run.bat run --scenario S2 --model cases/models/M2/M2_medium.stl   # 2. 单场景冒烟
python scripts/run_trial.py          # 3. 全链试采 + 自动报告（data/reports/）
```

---

## 场景与命令总览

`run.bat` = `PYTHONPATH=src python -m orca_perf.cli`。冒烟调试时加 `--min-free-gb 3.0`
放宽内存门槛（`run`/`suite`/`run-s1` 均支持）；自检任一项不通过即中止本轮、数据作废
（冷测/帧率另需管理员终端）；**正式基线保持默认 8GB**。

| 场景 | 命令 | 前提 / 典型耗时 |
|---|---|---|
| 环境检查 | `run.bat precheck` / `fingerprint --check` / `samples --verify` | — |
| **帧时间多轮** | `run.bat fps-suite --op rotate,pan,zoom --repeat 10 --warmup 1`<br>打点开销对照：`--op rotate --ab-trace` | 每操作热身 W 轮 + 正式 N 轮，每轮各算 PresentMon p95，再取各轮 p95 的中位数/范围/CV（不把各轮帧混成一个池）；任一正式轮失败则该组不可作基线。`--ab-trace`：trace 关/开交替（每轮交换先后抵消漂移），给出开销是否在噪声内。报告 `data/reports/fps_suite_*.json` |
| **外部工具** | `run.bat setup-tools` | PresentMon 缺失则 `winget install Intel.PresentMon.Console`（portable，无需管理员），再真实试采 2s 验证能按时退出、带 QPC 列。实测 2.6 在非提升、令牌不含 Performance Log Users 组时也能采本用户进程；试采失败才给权限方向提示。`precheck` 中 PresentMon 为不拦截项 |
| **黄金 datadir** | `run.bat golden`（换被测包后重建） | 每次启动都从 `data/golden/u1` 复制全新副本作 `--datadir`（不再用 `%APPDATA%`），`meta.datadir` 留档；冷启动在清缓存前复制。配置分三类：**必需**（首启向导完成、U1 机型/预设、zh_CN）、**去噪**（关闭启动时的预设同步/更新检查）、**保持 Orca 默认**（启动画面、每日提示、操作提示、自动备份、STEP 参数框、单实例——会改变被测路径，故意不写）。`orca.datadir_mode: user` 可退回用户目录 |
| **S1 启动** | `run.bat run-s1 --cache hot -n 5`<br>带文件：加 `--with-file <3mf>`<br>冷启动：`--cache cold`（需管理员终端） | 冷启动需 RAMMap 且进程已提权（未提权会被前置拒绝，防 UAC 挂起）｜热启动 ~16s/次 |
| **S2 加载** | `run.bat run --scenario S2 --model <模型>` | 终点＝「载入中」进度窗 OCR 消失｜M2 ~2–3s；STEP 自动确认网格化参数框（默认 0.003mm/0.5rad） |
| **S3 切片** | `run.bat run --scenario S3 --model <模型>` | 自动预加载｜终点＝「走线类型」面板出现｜M2 ~4s / M7 ~30s |
| **S4 导出** | `run.bat run --scenario S4 --model <模型> --out-dir <目录>` | 自动预加载+预切片｜产物纯 `*.gcode` 并校验 |
| **矩阵采样** | `run.bat suite --scenario S2 --samples M1,M2,M7 --repeat 5` | 多样本×多次、每次全新实例、自动 n/中位/P90/CV |
| **S5 资源** | `run.bat run --scenario S5_IDLE --duration 600`<br>`S5_RENDER`（旋转，~300s）｜`S5_COMPUTE`（切片峰值）<br>`S5_MULTI --instances 2`｜`S5_GRADIENT --tiers 0,25,50,75`｜`S5_CORES --cores 4` | 梯度全档需 ≥30GB 可用内存的干净环境 |
| **S7 长稳** | `run.bat run --scenario S7_LS --cycles 30` | 30 轮约 2–3h；3 轮快验 `--cycles 3`；泄漏结论需 n≥10 |
| **S7 帧率 / 视图操作** | `run.bat run --scenario S7_FPS --seconds 15 --param op=rotate`（`op=pan` / `op=zoom`）<br>插装包诊断：加 `--perf-trace` | SendInput 定速注入（默认 240Hz；低于显示刷新率或达成率 <90% 本轮作废——按需渲染下帧间隔会等于输入间隔）；PresentMon 以 `--qpc_time` 采样并按注入窗口截取 → `p95_ms` + `over_budget_pct`（预算 = 1000/窗口所在显示器刷新率）。`--perf-trace` 需 orca-test-bridge 插装包，另列画布 `render_cpu` / `swap_wait` / 帧间隔（诊断，不替代 PresentMon）。需 PresentMon Console + 管理员/Performance Log Users 组；缺失时只出诊断数据并判失败 |
| 试采全链 | `python scripts/run_trial.py` | 两轮 M2 + 一轮 M7，自动生成 MD 报告 |
| 桥旁证复核 | `run.bat run --scenario S2 --model <模型> --bridge-check`（`suite` 同样支持） | 需 orca-test-bridge 插桩包；计时口径不变，计时窗口外用桥内部状态复核终点（S2 对象数增加、S3 切片结果有效），旁证不成立判失败；激活桥多一个本机 HTTP 线程，**正式基线勿开** |
| 基线与判定 | `run.bat baseline --name v1 --run-ids <id,…>`<br>`run.bat compare --baseline data/baselines/v1.json` | 三层基线（v1/approved/candidate）＋黄红线判定 |
| 单跑报告 | `run.bat report --run-ids <id,…> --out <文件>.html` | 自包含 MD/HTML：汇总、聚合统计、自检、事件、指标；不指定 --out 时打印 JSON 聚合 |
| 飞书同步 | `run.bat sync --run-ids <id,…>`<br>`run.bat sync --baseline data/baselines/v1.json` | 需本机 lark-cli 登录；运行记录按 run_id、基线按 基线ID+场景+样本+设备 幂等 |
| 回归自检 | `pytest tests/ -q`（不启动 Orca）<br>`ORCA_PERF_LAUNCH_IT=1 pytest tests/ -q`（含真机门控） | — |

辅助工具：`scripts/gen_samples.py`（样本生成/登记）、`scripts/gen_step_m8.py`（M8 STEP 生成）、`scripts/export_preset.py`（统一 preset 展开入库）、`scripts/probe_selectors.py`（换版本重标 UI）、`scripts/probe_step_import.py`（STEP 导入时序标定）、`scripts/calibrate_ocr.py`（OCR 精度标定）。

---

## 常用工作流

**A. 单次验证一个场景**
```bash
run.bat run --scenario S3 --model cases/projects/M7_fullplate.3mf
```

**B. 回归初筛（方案：每版本 n=5）**
```bash
run.bat suite --scenario S2 --samples M1,M2,M3,M5,M7 --repeat 5
```
每次重复为全新实例，`repeat_index` 入 meta；结束输出中位数/P90/CV 并存 `data/reports/suite_*.json`。

**C. 建基线 / 比对**
```bash
run.bat baseline --name v1 --run-ids <suite JSON 里的 run_ids>   # 只取本批数据，避免混入历史调试 run
run.bat compare --baseline data/baselines/v1.json                # PASS/OBSERVE/RETEST/REGRESSION
```

**D. 全链试采 + 报告**
```bash
python scripts/run_trial.py        # → data/reports/试采报告_*.md
```

---

## 能力状态（2026-11-26）

| 能力 | 状态 | 说明 |
|---|---|---|
| S1 启动 | ✅ 真机验证 | 双里程碑计时；`startup_dialogs` 非空＝上轮非优雅退出，数据需审视 |
| S2 加载 | ✅ | Ctrl+I 导入，「载入中/加载文件」OCR 终点；打开工程 Ctrl+O 同法 |
| S3 切片 | ✅ | Ctrl+R 切片单盘，「走线类型」面板 OCR 终点 |
| S4 导出 | ✅ | 打印按钮左侧下拉→导出G-code文件→纯 `*.gcode`（Windows 保存框会补 .3mf 的坑已规避） |
| S5 资源（6 子场景） | ✅ 快验通过 | 采样含全部子进程；多开完成判据降级为 CPU 静默（证据字段标注） |
| S6 对话框 | ⏸ 批次三 | 低优先级 |
| S7 长稳 / 帧率 | ✅ / ✅代码就绪 | 长稳 30 轮约 2–3h；帧率 CLI 已适配 PresentMon 2.x，待管理员终端实跑采样 |
| 判定链路 | ✅ | 黄线观察区红线、小样本 P90 复测、资源佐证终判 |
| 飞书同步 | ✅ | 多维表格（运行记录/基线汇总）；run_id 幂等 upsert，本地 `synced.flag` 支持断网补传 |

---

## 关键机制（信赖来源）

- **引擎单路径**：所有场景经 `core/engine.py`，强制执行环境自检留痕、冷态真实准备
  （不可自动完成即拒绝，防假冷数据）、指纹漂移检测、run_id 落盘、进程清理。
- **四要素**：每个计时场景在 `config/scenarios.yaml` 声明起点/终点/成功证据/超时；
  终点必须脚本可判定（UIA 或 OCR），声明与实现强制一致。
- **OCR 信号源**：UIA 不可见的自绘控件走 OCR（WinRT，中文）；实测消失型 350ms /
  出现型 84ms（秒级场景误差 <1%，毫秒级场景禁用）；超时自动存诊断截图。
- **优雅退出纪律**：WM_CLOSE → 处理"是否保存" → 等自然退出，30s 超时才强杀。
  强杀会触发下次启动的「恢复」框（污染 S1 计时并形成死循环）——已修复并留证据字段。
- **采样口径**：CPU 100%＝单逻辑核（多核可超 100%）；最大值为"采样峰值"；
  进程口径＝主进程 + 全部子进程（WebView2 等）。
- **工作量证明**：3MF 会覆盖打印机/工艺配置，每轮记录实际生效值；循环切片须证明
  确实重算（层高微调值**不得回归上次切片快照**，否则跳过被识别为假数据）。

---

## 计时口径（各场景时间怎么算）

所有耗时用 `time.perf_counter()`（单调时钟），并在 `data/runs/<run_id>/events.jsonl`
留下 start/end 原始时间戳——报告与基线里的 `duration_ms` = 该场景 start→end，可逐轮复核。
OCR 判定终点时精度为 ±半个轮询周期（默认 0.25s），毫秒级场景（S6）不用 OCR。

| 场景 | 起点（start） | 终点（end） | 不计入计时窗口 |
|---|---|---|---|
| S1 启动 | 拉起进程（Popen）前一刻 | 主窗口**可交互**；退回「可见」 | 进程发现等待 |
| S2 加载 | 文件对话框点「打开」前一刻 | 「载入中/加载文件」OCR 消失 | 无（弹窗在窗口内，见下） |
| S3 切片 | 发送 Ctrl+R 前一刻 | 「走线类型」面板 OCR 出现 | 预加载（窗口外） |
| S4 导出 | 另存对话框点「保存」前一刻 | 文件出现，且 大小>0 + 稳定≥1s + 句柄释放 | 下拉菜单、选择菜单项、对话框输入路径、产物校验 |
| S5 资源 | —（无耗时指标） | — | —（指标是采样窗口内峰值/稳态） |
| S7_LS 长稳 | 每轮：层高微调 + Ctrl+R | 每轮「走线类型」出现 | 回准备页、微调动作 |
| S7_FPS 帧率 | 第一个注入事件（QPC） | 最后一个注入事件（QPC） | 启动与模型加载；帧数据只取注入窗口内 |

**S4 导出细则（最容易误解的部分）**

1. 起点是「保存」按钮点击前一刻——导出下拉、点「导出 G-code 文件」、另存对话框、输入路径全部在窗口外；
2. 终点三条件同时满足：文件存在且大小 > 0、大小连续稳定 **≥1 秒**、文件句柄已释放（可独占打开）；
3. 因要求「稳定 ≥1s」，读数 ≈ 真实写完时刻 + 最多 1s。这也是各样本导出耗时都挤在
   1.5–1.6s 的原因（固定确认等待 + 约 0.5s 实际写入）；版本间相对对比时偏差恒定，不影响判定；
4. 测的是「应用写完并关闭句柄」的应用侧完成，不是物理落盘（fsync）时间；
5. 产物校验（解析运动段/结束标记）在计时窗口外；校验失败则整轮记失败、不产耗时数据。

**S2 特殊样本**

- STEP：导入参数框（Linear/Angle Deflection）在计时窗口内自动确认，停留时间单记
  `metrics.step_dialog_ms`；
- 项目类 3MF（Bambu 等）：配置迁移/自定义预设/放弃或保留更改三个确认框在计时窗口内自动处理，
  处理后打印机归一到 Snapmaker U1、工艺归一到 0.20mm Standard（预置动作，在切片前完成）。

**S3 重算证明**：每轮必须由参数微调触发重算（层高微调值不得回归上次切片快照），
以产物时间戳更新为准入条件——否则源码会跳过已切好的盘，产出假数据。

**S7_LS 内存口径**：每轮在同一起点（「走线类型」出现）采集内存，泄漏结论需看整条序列
是否有持续增长趋势，单点值不入结论。

## 目录结构（顶层）

```
config/       settings / devices / scenarios / samples（全部参数数据化）
src/orca_perf/
  sysplat/    平台适配（windows 完整，mac/linux 骨架）
  env/        指纹与自检          driver/   启停/快捷键/对话框/OCR
  monitor/    1Hz 采样与资源受限   parser/   日志差分与产物校验
  core/       引擎/落盘/冷态/工作量证明/样本库
  scenarios/  S1–S4、S5×6、S7×2（协议+注册表）
  stats/      中位数/P90/CV、黄红线、佐证终判
  report/     聚合、三层基线对比、飞书同步（占位）
scripts/      run_trial / run_s5 / run_s7 / gen_samples / probe_selectors / calibrate_ocr
cases/        只读样本库（models/ projects/ presets/）
tests/        37 单测 + 门控集成（S1 端到端、S2→S3→S4 链）
data/         runs/（原始数据）· baselines/ · reports/ · cache/
```

---

## 前提与待办

| 项 | 说明 |
|---|---|
| 管理员终端 | 冷测（RAMMap -E）与 S7 帧率（PresentMon ETW）需以管理员身份运行 `run.bat`；非提升时框架前置拒绝并给指引 |
| RAMMap | 已装（`winget install --id Microsoft.Sysinternals.RAMMap`），`settings.yaml cold.rammap_exe` 已配置 |
| PresentMon | 已装 Console 版（`winget install --id Intel.PresentMon.Console`），已配置路径；采样需管理员或 Performance Log Users 组 |
| 环境整改 | 批次一基线前提：≥8GB 可用、虚拟显示器处置、Defender 白名单、高性能电源 |
| 资产遗留 | M6 多盘待 Orca 一次性组装；M8 STEP 已生成入库；统一 preset 已入库；两台参考机（DESKTOP-HRD69UA / LAPTOP-52LF7VPH）指纹待真机采集 |
| 飞书同步 | 已建表并启用：<https://snapmaker.feishu.cn/base/H6Abb1nj7aYp3ssoZjDcWd0Lndf>（认证复用本机 lark-cli 会话） |

## 扩展（mac / linux / 更多场景）

- 新平台：`sysplat/` 加适配器并注册，业务代码零改动；
- 新场景：`scenarios.yaml` 声明四要素 + `scenarios/` 加一个类并注册，引擎纪律自动继承；
- 新产品：驱动层与用例层按产品分目录，引擎/监控/统计/报告层直接复用。
