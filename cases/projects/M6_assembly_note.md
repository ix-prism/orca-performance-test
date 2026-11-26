# M6 多盘工程组装说明（一次性人工步骤）

盘归属是 Orca 私有元数据，脚本无法凭空生成多盘 3MF。步骤：
1. 打开 Orca，用 Ctrl+I 依次导入本目录 M6_src/plate01..10.3mf；
2. 每盘一组对象：全选该组 → 对象列表右键「移动到新盘」（或快捷键）建立盘号；
3. 保留 1–2 个空盘（规格要求含空盘）；
4. 另存为 cases/projects/M6_multiplate.3mf（冻结只读）；
5. 在 config/samples.yaml 登记 sha256/faces，并补 main_plate（主测非空盘）
   与 expected_objects（该盘预期对象数）。
