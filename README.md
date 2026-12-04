# Snapmaker Orca 性能测试框架（Windows）

基于《Snapmaker Orca 性能测试方案（Windows 基线建设）》的 Python 自动化工程：
一条命令完成"启动 → 加载 → 切片 → 导出 → 资源采样 → 基线对比"，全部数据可回溯。

```bash
cd orca-performance-test   # 与模型仓库 3mf-test-models 同级克隆（见下）
pip install -e .          # 或 pip install -r requirements.txt（之后用 run.bat 免设 PYTHONPATH）

run.bat precheck                     # 1. 环境自检（锁屏/内存/电源/残留进程）
run.bat golden --exe <被测包>/snapmaker-orca.exe                    # 2. 用被测包生成黄金 datadir
run.bat suite --scenario S2 --samples P_cube,M1 --repeat 1         # 3. 冒烟（样本 ID 见 config/samples.yaml）
```

---

## 测试模型（独立仓库）

模型正本在私有仓库 [ix-prism/3mf-test-models](https://github.com/ix-prism/3mf-test-models)，与本仓库**同级目录**克隆：

```bash
git clone git@github.com:ix-prism/3mf-test-models.git ../3mf-test-models   # 需要 git-lfs（M4 走 LFS）
python ../3mf-test-models/tools/verify.py                                  # 全部 OK
run.bat samples --verify                                                   # 登记表 sha256 与模型一致
```

`config/samples.yaml` 的 `models_root` 指向该仓库（环境变量 `ORCA_PERF_MODELS_ROOT` 可覆盖）。
M1–M7 / MB 是真实 3MF 工程（从 100 个真实用例全集中按样本矩阵挑出的代表；全集也在模型仓库 `real/`，供 100 例批量脚本使用），M8（STEP）与 `*_gen` 是程序化样本；统一工艺 preset 也在模型仓库 `presets/`。

## 场景与命令总览

`run.bat` = `PYTHONPATH=src python -m orca_perf.cli`。冒烟调试时加 `--min-free-gb 3.0`
放宽内存门槛（`run`/`suite`/`run-s1` 均支持）；自检任一项不通过即中止本轮、数据作废
（冷测/帧率另需管理员终端）；**正式基线保持默认 8GB**。

| 场景 | 命令 | 前提 / 典型耗时 |
|---|---|---|
| 环境检查 | `run.bat precheck` / `fingerprint --check` / `samples --verify` | — |
| **帧时间多轮** | `run.bat fps-suite --op rotate,pan,zoom --repeat 10 --warmup 1` | 纯黑盒采集（PresentMon / ETW Present，不依赖 bridge）：每操作热身 W 轮 + 正式 N 轮，每轮各算 p95，再取各轮 p95 的中位数/范围/CV；任一正式轮失败则该组不可作基线。报告 `data/reports/fps_suite_*.json` |
| **外部工具** | `run.bat setup-tools` | PresentMon 缺失则 `winget install Intel.PresentMon.Console`（portable，无需管理员），再真实试采 2s 验证能按时退出、带 QPC 列。实测 2.6 在非提升、令牌不含 Performance Log Users 组时也能采本用户进程；试采失败才给权限方向提示。`precheck` 中 PresentMon 为不拦截项 |
| **黄金 datadir** | `run.bat golden`（换被测包后重建） | 每次启动都从 `data/golden/u1` 复制全新副本作 `--datadir`（不再用 `%APPDATA%`），`meta.datadir` 留档；冷启动在清缓存前复制。配置分三类：**必需**（首启向导完成、U1 机型/预设、zh_CN）、**去噪**（关闭启动时的预设同步/更新检查）、**保持 Orca 默认**（启动画面、每日提示、操作提示、自动备份、STEP 参数框、单实例——会改变被测路径，故意不写）。`orca.datadir_mode: user` 可退回用户目录 |
| **S1 启动** | `run.bat run-s1 --cache hot -n 5`<br>带文件：加 `--with-file <3mf>`<br>冷启动：`--cache cold`（需管理员终端） | 冷启动需 RAMMap 且进程已提权（未提权会被前置拒绝，防 UAC 挂起）｜热启动 ~16s/次 |
| **S2 加载** | `run.bat run --scenario S2 --model <模型>`（或 `suite --samples M1,P_cube,…`） | 工程 3MF 走「打开项目」，STL/STEP 走导入；终点为控件状态机（零 OCR）；STEP 自动确认网格化参数框 |
| **S3 切片** | `run.bat run --scenario S3 --model <模型>` | 自动预置：原生 Snapmaker 工程用自带工艺；第三方机型工程（Bambu 等）用 U1 0.20mm Standard 标准化副本（`metrics.effective_prep.config_mode`）；终点＝主按钮可用 |
| **S4 导出** | `run.bat run --scenario S4 --model <模型> --out-dir <目录>` | 自动预加载+预切片｜产物纯 `*.gcode`，计时窗口外校验刀路并核对实际预设（`metrics.preset_check`，见「S4 导出细则」） |
| **矩阵采样** | `run.bat suite --scenario S2 --samples M1,M2,M7 --repeat 5` | 多样本×多次、每次全新实例、自动 n/中位/P90/CV |
| **S5 资源** | `run.bat run --scenario S5_IDLE --duration 600`<br>`S5_RENDER`（旋转，~300s）｜`S5_COMPUTE`（切片峰值）<br>`S5_MULTI --instances 2`｜`S5_GRADIENT --tiers 0,25,50,75`｜`S5_CORES --cores 4` | 梯度全档需 ≥30GB 可用内存的干净环境 |
| **S7 长稳** | `run.bat run --scenario S7_LS --cycles 30` | 30 轮约 2–3h；3 轮快验 `--cycles 3`；泄漏结论需 n≥10 |
| **S7 帧率 / 视图操作** | `run.bat run --scenario S7_FPS --seconds 15 --param op=rotate`（`op=pan` / `op=zoom`） | 纯黑盒方案（不依赖 bridge）：SendInput 定速注入（默认 240Hz；低于显示刷新率或达成率 <90% 本轮作废——按需渲染下帧间隔会等于输入间隔）；PresentMon / ETW Present 按注入窗口截取 → `p95_ms` + `over_budget_pct`（预算 = 1000/窗口所在显示器刷新率）。需 PresentMon Console 或管理员/Performance Log Users 组 |
| 试采全链 | `python scripts/run_trial.py` | 两轮 M2 + 一轮 M7，自动生成 MD 报告 |
| **基线建设** | `run.bat baseline create --tier candidate --run-ids <id,…> --device <设备>`<br>`run.bat baseline promote --file <候选文件> --tier v1\|approved --reviewer <评审人>`<br>`run.bat baseline list` | 方案第 7 章。create 逐组校验（采样数、无失败轮、CV≤10%、事件齐全、单一构建、单一指纹、无漂移、设备已登记、渠道已填）并带完整身份字段；**只有 promote 能晋级且必须记评审人**；v1 冻结后需 `--replace-v1` 才能重建。注册表 `data/baselines/<设备>/index.json` |
| **回归判定** | `run.bat compare --run-ids <id,…>`（默认取本设备 approved + v1） | 三层报告：同时给相对上一批准与相对锚点 v1 的增量；环境指纹不一致 → `ENV_CHANGED` 不判定；耗时/内存（Private Bytes）/帧率分别按阈值表判；附 Mann-Whitney U 精确 p（参考）与建议 n＝16×(CV÷红线差)²。报告 `data/reports/compare_*.md/.json` |
| **交替复测** | `run.bat retest --baseline-exe <旧包> --candidate-exe <新包> --scenario S2 --models <模型> -n 5` | 黄线 / RETEST 时用：两包 ABAB（每轮交换先后）各跑 n 次后直接对比 |
| 测指定包 | `run`/`suite`/`fps-suite` 加 `--exe <snapmaker-orca.exe>` | 覆盖 settings.yaml 的被测包；`meta.orca_version` 纯黑盒读取 PE 版本、`build_id`（exe+主 DLL 哈希）、渠道/安装方式（settings `orca.channel` / `orca.install_method`） |
| 单跑报告 | `run.bat report --run-ids <id,…> --out <文件>.html` | 自包含 MD/HTML：汇总、聚合统计、自检、事件、指标；不指定 --out 时打印 JSON 聚合 |
| 回归自检 | `pytest tests/ -q`（130+ 离线单测，不启动 Orca；SSH / Session 0 下也能跑）<br>`ORCA_PERF_LAUNCH_IT=1 pytest tests/ -q`（含真机门控） | — |

---

## 批量基线与 L1 零插装工具（`scripts/`）

在单场景引擎之外，针对发布包/便携包提供了直接可用的批量基线与对比脚本（默认读取 `ORCA_EXE_PATH` 或 `config/settings.yaml` 的 `exe_path`）：

| 脚本 | 定位与能力 | 常用命令 |
|---|---|---|
| `scripts/run_gui_baseline_100.py` | **100 模型真实 GUI 全链基线**（纯 Win32 控件句柄状态机、零 OCR 计时；覆盖 S1 热启动、S2 打开工程、S3「切片单盘」、S4 纯 `*.gcode` 导出+刀路校验、全进程树 `Private Bytes` 峰值；支持 `--resume` 与 `--report-only`） | `python scripts/run_gui_baseline_100.py --exe <exe> --out-prefix data/reports/gui_v1`<br>断点续跑：`--resume`；仅重绘报告：`--report-only`；覆盖模型目录：`--models-dir <dir>` |
| `scripts/compare_gui_baselines.py` | **双版本 GUI 基线 A/B 对比**：按 8%（耗时）/ 5%（内存）红线判定 `PASS/REGRESSION`，输出 S3 切片核心对照、状态翻转与 Top 10 退化/加速模型 | `python scripts/compare_gui_baselines.py --base base.json --cand cand.json --out diff.md` |
| `scripts/run_gui_basic_ab.py` | **13 基本模型真实 GUI ABAB 对比**（`P_cube`–`P_torus`、`M8` STEP、`M1`–`M7`、`MB_P1S`；全链含 S1 热启动、S2–S5、S4 多格式导出、S6 对话框，自动写入独立基本模型 JSON 库 `data/perf_store_basic/`） | `python scripts/run_gui_basic_ab.py --s1-rounds 3`<br>仅重建 JSON 库：`--store-only` |
| `scripts/perf_store.py` | **规范化增量性能账本（Schema v2.0）**：固化 S1–S7 共 30 个测试槽位与 36 字段单模型明细（`data/perf_store/` 与 `data/perf_store_basic/`），支持 `add-build` / `ingest-run` / `merge-slot` / `validate` | `python scripts/perf_store.py validate`<br>`python scripts/perf_store.py ingest-run --build-id <id> --run-dir data/runs/<run_id> --rebuild-dashboard` |
| `scripts/build_perf_dashboard.py` | **离线/静态服务器双模式纯白 HTML 性能看板**：支持离线单文件打开，也支持 HTTP(S) 下自动 `fetch` 外置 JSON 与多数据集切换；`--export-web web` 一键生成静态展示目录 [web/](web/README.md) | `python scripts/build_perf_dashboard.py --export-web web`（生成 `web/index.html` + `web/data/`） |
| `scripts/run_l1_suite.py` | **L1 零插装基线**：`datadir_golden` 复制 + `ORCA_STARTUP_PROFILE=1`（`T_show`/`T_ready` 阶段拆解）+ 三档 CLI 切片（`small`/`multi`/`tree`） | `python scripts/run_l1_suite.py --exe <exe> --runs 3 --tag <tag>` |
| `scripts/run_export_cli.py` | **100 模型无头 CLI 批量基线**：`--slice 1` 串行测加载+切片+导出，支持第三方 Bambu 3MF 临时副本 U1 标准化（热床居中 + 挤出机槽位映射）；与 GUI runner 一样屏蔽工程内 `post_process` 并核对实际预设（`preset_check` 列） | `python scripts/run_export_cli.py --exe <exe>`（默认读模型仓库 `real/`；`--models-dir <dir>` 可指向别的目录） |

辅助工具：`scripts/gen_samples.py`（样本生成/登记）、`scripts/gen_step_m8.py`（M8 STEP 生成）、`scripts/export_preset.py`（统一 preset 展开入库）、`scripts/probe_selectors.py`（换版本重标 UI）、`scripts/probe_step_import.py`（STEP 导入时序标定）、`scripts/calibrate_ocr.py`（OCR 精度标定）。纯 Win32/wx GUI 自动化源码机制与用法详见 [docs/GUI_WIN32_AUTOMATION.md](docs/GUI_WIN32_AUTOMATION.md)。

---

## 性能看板与静态展示目录结构（`web/`）

仓库自带可直接部署到任意纯静态服务器（Nginx / Caddy / IIS / GitHub Pages，无需后端与数据库）的示例目录 [`web/`](web/)，完整部署说明与 Nginx 配置见 [web/README.md](web/README.md)。

- **在线演示（GitHub Pages）**：https://ix-prism.github.io/orca-performance-test/
- **全量 100 模型直达**：https://ix-prism.github.io/orca-performance-test/?data=./data/perf_store/perf_history.json

```text
web/
├── index.html                           # 固定展示页（HTTP 下自动 fetch 外置 JSON，本地双击自动回退内联数据）
├── .nojekyll                            # 禁用 GitHub Pages Jekyll 解析
├── README.md                            # 部署说明、Nginx 配置示例与更新流程
└── data/
    ├── perf_store_basic/                # 基本模型矩阵（13 样本，首页默认数据源）
    │   ├── schema.json                  # Schema v2.0 固定 30 槽位与 36 字段单模型模板
    │   ├── perf_history.json            # 汇总历史（页面直接 fetch）
    │   └── builds/                      # 单版本明细 JSON
    │       ├── 250-196-e0de1f5.json
    │       └── 250-197-afbd2c2.json
    └── perf_store/                      # 100 模型全量数据（右上角下拉框一键切换）
        ├── schema.json
        ├── perf_history.json
        └── builds/
            ├── portable_bd7057c.json
            ├── 250-196-e0de1f5.json
            └── 250-197-afbd2c2.json
```

**日常更新方式（不动 `index.html`，仅更新 JSON）**：
```bash
python scripts/perf_store.py --store-dir data/perf_store_basic add-build --build-id <new_id> --from <run.json>
python scripts/build_perf_dashboard.py --export-web web   # 同步到 web/，或直接覆盖服务器上的 web/data/ JSON
```

---

## 常用工作流

**A. 单次验证一个场景**
```bash
run.bat suite --scenario S3 --samples M7 --repeat 1           # 样本 ID → 模型仓库
run.bat run --scenario S3 --model <任意 3MF / STL 路径>          # 或直接给路径
```

**B. 回归初筛（方案：每版本 n=5）**
```bash
run.bat suite --scenario S2 --samples M1,M2,M3,M5,M7 --repeat 5
```
每次重复为全新实例，`repeat_index` 入 meta；结束输出中位数/P90/CV 并存 `data/reports/suite_*.json`。

**C. 建基线 v1（批次一）/ 每版本回归**
```bash
# 1) 发布包上按 n=10 采样（--order interleaved 默认：每轮内样本随机、轮间交错）
run.bat suite --exe <release>/snapmaker-orca.exe --scenario S2 --samples M1,M2,M7 --repeat 10 --device <device_id>
# 2) 生成候选文件并逐组校验（BAD 组写明原因）
run.bat baseline create --tier v1 --run-ids <suite JSON 里的 run_ids> --device <device_id>
# 3) 评审通过后人工晋级（v1 冻结；以后每个批准版本晋级为 approved）
run.bat baseline promote --file data/baselines/candidates/<文件>.json --tier v1 --reviewer <评审人>
# 4) 新版本 n=5 初筛 → 三层对比
run.bat suite --exe <新版>/snapmaker-orca.exe --scenario S2 --samples M1,M2,M7 --repeat 5 --device <device_id>
run.bat compare --run-ids <本批 run_ids>                         # PASS/OBSERVE/RETEST/REGRESSION/ENV_CHANGED
# 5) 黄线 / RETEST → 同机交替复测
run.bat retest --baseline-exe <批准版> --candidate-exe <新版> --scenario S2 --samples M2 -n 5
```

**D. 全链试采 + 报告**
```bash
python scripts/run_trial.py        # → data/reports/试采报告_*.md
```

---

## 能力状态（2026-12-03）

| 能力 | 状态 | 说明 |
|---|---|---|
| S1 启动 | ✅ 真机验证 | 日志锚点计时（`T_show` / `T_ready`）；`startup_dialogs` 非空＝上轮非优雅退出，数据需审视 |
| S2 加载 | ✅ 已验证（Windows 10/11） | 工程 3MF「打开项目」/ STL·STEP 导入（顶栏原生 `#32768 + MN_GETHMENU + WM_COMMAND`，隔离桌面可用）；M8 STEP 参数框经 `wxID_OK=5100` 自动确认；纯 Win32 控件状态机终点（零 OCR） |
| S3 切片 | ✅ 已验证（Windows 10/11） | 点「切片单盘 / 切片所有盘（`--param slice_all=1`）」→ 主按钮可用且切片按钮禁用（HWND 50ms 轮询）；支持 M4 百万面细分弹窗检查（`--param subdivision_check=1`）及 `project_norm.build_sweep_variants` 参数扫描/树状支撑 3MF 工厂 |
| S4 导出 | ✅ 已验证（Windows 10/11） | 支持 `--format gcode\|3mf_normal\|3mf_compact\|stl` 四格式导出与完整性校验（纯 `*.gcode` 含刀路与实际预设核对 + `post_process` 为空），统一记录 `export_mb_s` 写盘吞吐 |
| S5 资源（6 子场景） | ✅ 快验通过 | `S5_COMPUTE`/`S5_GRADIENT`/`S5_CORES` 已去 OCR 化改用 `slice_plate`；`S5_IDLE`/`S5_RENDER`/`S5_COMPUTE` 接入 `GpuEngineSampler (typeperf)`；采样含全部子进程 |
| S6 对话框 | ✅ 已验证（Windows 10/11） | 覆盖 `preferences`/`about`/`calib_temp`/`calib_pa` 等高频对话框；非阻塞 `PostMessage(WM_COMMAND)` 触发 + 仅可见窗口快照兼容单例隐藏窗 + `WM_CLOSE` 自动关闭（零 OCR） |
| S7 长稳 / 帧率 | ✅ / ✅ | 长稳 `S7_LS` 已迁移至零 OCR `slice_plate`；帧率 PresentMon 2.x，PresentMon 无帧时（如 NVIDIA OpenGL 窗口化环境）自动改用 ETW Present 帧源 |
| 判定链路与看板 | ✅ | 黄线观察区红线、小样本 P90 复测、资源佐证终判；`scripts/perf_store.py` 30 槽位增量账本 + `scripts/build_perf_dashboard.py` 离线 HTML 看板 |

---

## 关键机制（信赖来源）

- **引擎单路径**：所有场景经 `core/engine.py`，强制执行环境自检留痕、冷态真实准备
  （不可自动完成即拒绝，防假冷数据）、指纹漂移检测、run_id 落盘、进程清理。
- **四要素**：每个计时场景在 `config/scenarios.yaml` 声明起点/终点/成功证据/超时；
  终点必须脚本可判定，声明与实现强制一致。
- **Win32 控件状态机**（S2–S4）：窗口消息驱动 + HWND 状态轮询（进度窗、标题、按钮可用性），
  计时起止零 OCR；系统文件对话框按钮用 SendMessage 同步点击（高 DPI / 远程桌面下 PostMessage 可能不生效）。
- **OCR 信号源**（S7_LS 等仍用）：UIA 不可见的自绘控件走 OCR（WinRT，中文）；实测消失型 350ms /
  出现型 84ms（秒级场景误差 <1%，毫秒级场景禁用）；超时自动存诊断截图。S2–S4 中 OCR 只用于
  首次定位顶栏「文件」与读取未知自绘弹窗正文，不参与计时。
- **优雅退出纪律**：WM_CLOSE → 处理"是否保存" → 等自然退出，30s 超时才强杀。
  强杀会触发下次启动的「恢复」框（污染 S1 计时并形成死循环）——已修复并留证据字段。
- **采样口径**：CPU 100%＝单逻辑核（多核可超 100%）；最大值为"采样峰值"；
  进程口径＝主进程 + 全部子进程（WebView2 等）。
- **工作量证明**：3MF 会覆盖打印机/工艺配置，每轮记录实际生效值，S4 导出后再按 G-code 配置块核对
  （防被测程序悄悄换预设）；循环切片须证明
  确实重算（层高微调值**不得回归上次切片快照**，否则跳过被识别为假数据）。

---

## 计时口径（各场景时间怎么算）

所有耗时用 `time.perf_counter()`（单调时钟），并在 `data/runs/<run_id>/events.jsonl`
留下 start/end 原始时间戳——报告与基线里的 `duration_ms` = 该场景 start→end，可逐轮复核。
OCR 判定终点时精度为 ±半个轮询周期（默认 0.25s），毫秒级场景（S6）不用 OCR。

| 场景 | 起点（start） | 终点（end） | 不计入计时窗口 |
|---|---|---|---|
| S1 启动 | 进程 StartTime | **T_ready**＝日志 `finished post_init` 时间戳；**T_show**＝`main frame firstly shown`（`ORCA_STARTUP_PROFILE=1`，golden 日志级别 info）；UIA 可见/可交互另列对照 | 日志等待与解析（窗口外） |
| S2 加载 | 文件对话框点「打开」前一刻 | 控件状态机（零 OCR）：进度窗（标题含 载入/加载）消失或窗口标题变为新文件名，且「切片单盘」可见、无阻塞弹窗；错误弹窗早停 | 唤起文件对话框；工程打开后 2.5s 预设落地等待 |
| S3 切片 | 点「切片单盘」前一刻（窗口消息） | 工具栏主按钮可用且「切片单盘」禁用（HWND 50ms 轮询）；未启动自动重点一次 | 预置（原生工程原样 / 第三方 U1 标准化副本） |
| S4 导出 | 另存对话框点「保存」前一刻 | 文件出现，且 大小>0 + 稳定≥1s + 句柄释放 | 工具栏 split button 切到「导出G-code文件」（控件定位，无坐标/OCR）、输入路径、产物校验 |
| S5 资源 | —（无耗时指标） | — | —（指标是采样窗口内峰值/稳态及可选 `typeperf` GPU 利用率） |
| S6 对话框 | 非阻塞 `PostMessage(WM_COMMAND)` 派发前一刻 | 目标对话框可见且 `IsWindowEnabled == True`（10ms 轮询，零 OCR） | 顶栏弹出菜单定位与 `wID` 读取、`WM_CLOSE` 关闭清理 |
| S7_LS 长稳 | 每轮：参数微调后点「切片单盘」 | 每轮主按钮可用且「切片单盘」禁用（HWND 50ms 轮询，零 OCR） | 回准备页、微调动作、静置采样 |
| S7_FPS 帧率 | 第一个注入事件（QPC） | 最后一个注入事件（QPC） | 启动与模型加载；帧数据只取注入窗口内。帧源 `--frame-source auto`：PresentMon 有帧用它，缺失或未归因到被测进程时自动改用 ETW DxgKrnl Present 间隔（同义于 MsBetweenPresents），所用帧源写进 `metrics.frames.frame_source`，基线只同源比较 |

**S4 导出细则（最容易误解的部分）**

1. 起点是「保存」按钮点击前一刻——导出下拉、点「导出 G-code 文件」、另存对话框、输入路径全部在窗口外；
2. 终点三条件同时满足：文件存在且大小 > 0、大小连续稳定 **≥1 秒**、文件句柄已释放（可独占打开）；
3. 因要求「稳定 ≥1s」，读数 ≈ 真实写完时刻 + 最多 1s。这也是各样本导出耗时都挤在
   1.5–1.6s 的原因（固定确认等待 + 约 0.5s 实际写入）；版本间相对对比时偏差恒定，不影响判定；
4. 测的是「应用写完并关闭句柄」的应用侧完成，不是物理落盘（fsync）时间；
5. 产物校验（解析运动段/结束标记）在计时窗口外；校验失败则整轮记失败、不产耗时数据。
6. **实际预设核对**（计时窗口外，`metrics.preset_check`）：读 G-code 末尾 `CONFIG_BLOCK`，
   - 工程声明的是被测包**系统预设**时，`printer_settings_id` / `print_settings_id` 必须一致；
   - 工程改过的参数（`different_settings_to_system` 的工艺项与机器项）+ 关键参数（层高、墙数、顶底层、
     填充率/图案、支撑、喷嘴、床尺寸）逐项一致——作者自建预设在执行机上不存在，Orca 会按父预设 + 修改载入
     （id 变成父预设名，如 GC042 `0.20 Standard` → `0.20mm Standard`），所以这类工程只核参数不核 id；
   - 非工程输入（STL / STEP）只要求打印机为 Snapmaker U1；
   - `post_process` 必须为空。
   任一不符整轮记失败（引擎 S4；批量 runner 记 `fail_stage=S4_preset_check`；`run_export_cli.py` 同样核对）。

**后处理脚本屏蔽**：3MF 工程可携带 `post_process`（导出 G-code 时由 Orca 执行的外部程序）。送进被测程序的
输入一律不带脚本：原生工程带脚本时改用清空后的工作副本（正本不动，被清掉的内容记 `post_process_blanked`），
U1 标准化副本强制为空。对应实现 `core/project_norm.prepare_input` / `safe_input`。

**S2 特殊样本**

- STEP：导入参数框（Linear/Angle Deflection）在计时窗口内自动确认，停留时间单记
  `metrics.step_dialog_ms`；
- 项目类 3MF：配置迁移/自定义预设/放弃或保留更改三个确认框在计时窗口内自动处理。S2 打开的是正本
  （第三方工程如 MB 的机型迁移本身就是被测内容）；S3/S4 预置才区分：原生 Snapmaker 工程原样、
  第三方机型工程改用 U1 0.20mm Standard 标准化副本（`config_mode=u1_normalized`）。
- 口径提醒：原生工程按工程自带工艺切片（如 M2 = 0.20mm High Quality），不再统一切到 0.20mm Standard，
  12-01 及以前的数据与现在不可比。

**S3 重算证明**：每轮必须由参数微调触发重算（层高微调值不得回归上次切片快照），
以产物时间戳更新为准入条件——否则源码会跳过已切好的盘，产出假数据。

**内存口径**：主口径 Private Bytes（`private_mb` / `private_peak_mb`），工作集（`ws_mb`）另列备查。
S7_LS 每轮在同一起点（「走线类型」出现）采集，泄漏结论看整条 Private Bytes 序列是否持续增长，单点值不入结论。

**注入前置检查**：输入桌面必须是 Default（锁屏时前台是 LockApp、截屏也能成功，旧检查会放行），
拖动轨迹上每个点下的窗口必须属于被测进程（计划任务的控制台窗口曾挡住画布）；不满足即本轮失败。

## 目录结构（顶层）

```
config/       settings / devices / scenarios / samples（全部参数数据化）
src/orca_perf/
  sysplat/    平台适配（windows 完整，mac/linux 骨架）
  env/        指纹与自检          driver/   启停 / win32gui（共用 GUI 驱动）/ 输入注入 / OCR
  monitor/    1Hz 采样与资源受限   parser/   日志差分与产物校验
  core/       引擎/落盘/冷态/工作量证明/样本库
  scenarios/  S1–S4、S5×6、S7×2（协议+注册表）
  stats/      中位数/P90/CV、黄红线、佐证终判
  report/     聚合、三层基线对比
scripts/      run_gui_baseline_100 / compare_gui_baselines / run_l1_suite / run_export_cli / run_trial / run_s5 / run_s7 / gen_samples
cases/        旧样本目录说明（模型正本已迁到 ../3mf-test-models；presets/ 待补）
tests/        离线单测 + 门控集成（S1 端到端、S2→S3→S4 链）
data/         runs/（原始数据）· baselines/ · reports/ · cache/ · l1/
```

---

## 前提与待办

后续计划与优先级见 [ROADMAP.md](ROADMAP.md)。

| 项 | 说明 |
|---|---|
| 管理员终端 | 冷测（RAMMap -E）与 S7 帧率（PresentMon ETW）需以管理员身份运行 `run.bat`；非提升时框架前置拒绝并给指引 |
| RAMMap | 已装（`winget install --id Microsoft.Sysinternals.RAMMap`），`settings.yaml cold.rammap_exe` 已配置 |
| PresentMon | 已装 Console 版（`winget install --id Intel.PresentMon.Console`），已配置路径；采样需管理员或 Performance Log Users 组 |
| 环境整改 | 批次一基线前提：≥8GB 可用、虚拟显示器处置、Defender 白名单、高性能电源 |
| 资产管理 | 模型统一由外部模型仓库提供；统一 preset JSON 由 `scripts/export_preset.py` 随版本冻结；新执行机接入时按 `config/devices.yaml` 登记设备指纹 |

## 扩展（mac / linux / 更多场景）

- 新平台：`sysplat/` 加适配器并注册，业务代码零改动；
- 新场景：`scenarios.yaml` 声明四要素 + `scenarios/` 加一个类并注册，引擎纪律自动继承；
- 新产品：驱动层与用例层按产品分目录，引擎/监控/统计/报告层直接复用。
