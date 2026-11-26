# 用例层（只读样本库）—— 方案 4.1 / 4.2

本目录是模型与配置的**只读档案库**，对应方案"样本库以只读方式挂载"：

```
cases/
├── models/M1..M9/     # 模型文件本体，按样本 ID 归档（登记表：config/samples.yaml）
├── projects/          # 3MF 工程（M6 多盘、M7 满盘等含工程配置的样本）
└── presets/           # 切片配置入库（统一 preset 导出的 JSON，参与哈希校验防漂移）
```

## 纪律

1. **只读**：任何测试流程不得写本目录；执行时由 `core/coldstart.prep_work_copy`
   复制新副本到 `data/cache/work/`（工作区），副本可写、正本不可写。
2. **入库即登记**：文件放入后在 `config/samples.yaml` 补 path / sha256 / faces；
   M6 还须补 `main_plate`（主测非空盘）与 `expected_objects`（预期对象数）。
3. **校验不过即拒测**：sha256 或面数与登记不一致时，本轮直接作废并回溯副本
   （方案风险表：样本漂移预警）。
4. **大文件不入 git**：本目录二进制内容默认 gitignore（见根 .gitignore），
   由样本生成脚本或归档包分发；目录结构与 README 入库。

## 完整性校验

```bash
python -m orca_perf.cli samples           # 列出登记与文件状态
python -m orca_perf.cli samples --verify  # 逐样本 sha256 校验
```

## 样本生成

样本优先脚本参数化生成（网格细分控制面数、阵列复制构造满盘、多盘拼装，
方案 4.2），生成脚本建议后续存放于 `scripts/gen_samples/`。
