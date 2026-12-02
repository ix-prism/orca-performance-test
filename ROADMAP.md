# 后续计划（2026-12-02）

> 现状：main 已合入 `fix/p0-env-compat`（L1 零插装套件、8% 判退规则、100 模型纯 Win32 GUI 基线 runner、A/B 对比工具）。
> 基线管理（create / promote / compare / retest）、ETW Present 帧源、日志锚点启动口径、模型仓库
> [ix-prism/3mf-test-models](https://github.com/ix-prism/3mf-test-models) 已就绪。
> bridge 相关的拆分与功能规划暂缓，见 orca-misc《性能测试后续规划_暂缓项》《orca-test-bridge_采用优劣势评估》。

## P0：基线 v1 落地（发布包）

| # | 事项 | 说明 / 完成标准 |
|---|---|---|
| 1 | **合并两套 GUI 驱动** | `scripts/run_gui_baseline_100.py` 的纯 Win32 HWND + PrintWindow 状态机（零 OCR 计时）与预设处理（原生 U1 工程原样测；Bambu 工程只替换临时副本的 `project_settings.config` 为展平的 U1 0.20mm Standard，标 `u1_normalized`）并入引擎的 S2/S3/S4，取代 OCR 终点与下拉切换工艺（X99 150% 缩放下工艺下拉弹层出不来，S3/S4 预置失败）。完成标准：S2/S3/S4 都走引擎、产出 run 目录，能被 `baseline create/compare` 直接消费 |
| 2 | **统一判退口径** | `settings.yaml` 时间红线已改为 8%（规范 P0 门槛），黄线 5%；`stats.verdict.check_l1_regression`（8% + 切片 2×基线极差）与 `report/compare.py` 三层判定、`scripts/compare_gui_baselines.py` 收敛到同一套判定函数，避免同一数据三处结论不一致 |
| 3 | **模型来源统一到模型仓库** | `run_gui_baseline_100.py` / `run_export_cli.py` 默认读 `export_cases.yaml` 的 `source_dir`（E: 盘，执行机上不存在）→ 改读模型仓库；决定 100 个真实用例是否全部入库（约 2.4GB，需评估 Git LFS 配额），否则按 `catalog/real_cases.json` 分批补入 |
| 4 | **M8 STEP 导入** | 发布包 v2.4.2 上「Step file import parameters」框的自绘「确认」点击失效（冒烟 1/1 失败，合成样本跑 8 轮失败 1 轮）；修复前 v1 不含 M8 组 |
| 5 | **X99 采集 v1** | v2.4.2 portable（GitHub Releases，签名有效）：S1 已有 10 轮（T_ready 中位 13.20s，CV 0.4%）；补 S2（M1–M7、MB）/ S3（M2、M3、M4、M7）/ S4（M2、M7）各 n=10 → `baseline create --tier v1` → 评审 → `promote` |
| 6 | **主力机设备基线** | 方案主基线设备是 pt_work_pc / DESKTOP-HRD69UA（X99 为远程参考机，数据单列）：在主力机按同一流程建 v1；DESKTOP-HRD69UA 指纹待真机登记 |
| 7 | **执行机环境** | 正式采集前：高性能电源（suite 前后切换并恢复）、Defender 白名单、`settings.yaml` 填 `channel` / `install_method`、`run.bat golden` 用被测包重建 |

## P1：稳定性与覆盖

| # | 事项 | 说明 |
|---|---|---|
| 8 | 无人值守锁屏 | X99 冒烟中途锁屏一次（原因未明，安全审计未开）；suite 已能暂停等待解锁，仍需查清来源（GameViewer 断开锁定？）并在执行机关闭 |
| 9 | 导入完成判定去 OCR | 找发布包日志里的加载完成锚点；OCR 精度 ±250ms，对 M1/M2 这类 2–5s 的加载不够 8% 门槛 |
| 10 | S7 帧时间基线 | `fps-suite` rotate/pan/zoom 各 n=10（X99 自动走 ETW Present 帧源）；基线只与同帧源比较 |
| 11 | 统一 preset 文件 | `cases/presets/*.json` 不在 git 里、执行机上缺失：`scripts/export_preset.py` 生成后放入模型仓库并登记 sha256 |
| 12 | 样本补全 | M6 指定主测盘号；M9 由 M4 切片产物派生；M5 复杂几何目前只有程序化小样本（648 面），从真实集挑代表 |
| 13 | 飞书基线表 | 基线文件 schema 2 的身份字段（指纹、build_id、渠道、评审人）目前并入「备注」；表结构补列后改为独立字段 |

## 暂缓（不在本仓库近期范围）

- 测试包拆分为「发布包黑盒 / bridge 插装」两部分、bridge 功能规划（坐标查询、完成判定接口、trace span 扩充、trace-only 构建等）——见 orca-misc。
- computer-use 类方案（如 cua）不进入测量层。
