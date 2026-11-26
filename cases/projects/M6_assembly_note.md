# M6 多盘工程组装说明（一次性人工步骤）

盘归属是 Orca 私有元数据（3MF 内 Metadata/plate_N.json + plater data 的
obj_inst_map），脚本无法凭空生成多盘 3MF。实测（2026-11-26）对象列表为自绘
wxDataViewCtrl，UIA 只能看到容器（无行项文本），无法按名称选择对象组——
坐标点击自动化脆弱且可能产出错误盘归属，故仍按一次性人工步骤执行。

步骤：
1. 打开 Orca，用 Ctrl+I 依次导入本目录 M6_src/plate01..10.3mf；
2. 每盘一组对象：全选该组 → 对象列表右键「移动到新盘」建立盘号；
3. 保留 1–2 个空盘（规格要求含空盘）；
4. 另存为 cases/projects/M6_multiplate.3mf（冻结只读）；
5. 在 config/samples.yaml 登记 sha256/faces，并补 main_plate（主测非空盘）
   与 expected_objects（该盘预期对象数）。

验收（每次改动样本后重跑）：
- 打开工程应看到 10 个盘（含 1–2 空盘），对象总数与登记 expected_objects 一致；
- `run.bat samples --verify` 的 M6 行 sha256 一致。
