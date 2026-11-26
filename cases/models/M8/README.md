# M8 STEP 源文件（B-rep 装配）

由 `scripts/gen_step_m8.py` 用 gmsh 的 OpenCASCADE 内核参数化生成（无需 FreeCAD/CAD）：
11 个 B-rep 实体 —— 带孔底板、6 孔圆盘、4 立柱、顶板、2 个 L 形托架、球座与锥台，
含平面/圆柱/球/锥面特征。参数固定在脚本里，重跑结果一致（sha256 可复现）。

```bash
pip install gmsh                 # OCC 内核随 wheel 提供
python scripts/gen_step_m8.py            # 生成并打印 sha256
python scripts/gen_step_m8.py --register # 回填 config/samples.yaml
```

Orca 导入行为（2026-11-26 实测）：
- 先弹 "Step file import parameters"（Linear Deflection 0.003 / Angle 0.5 /
  Split compound / 三角面数预览），OK 按钮为 wxWindowNR 自绘控件（文本「确认」）；
- 框架自动按文本点击并等待关闭，`metrics.step_param_dialog/step_dialog_ms` 留痕；
- 三角面数随偏差设置变化（默认偏差下约 5.5 万面）；
- 正式基线建议在 Orca 设置里关闭 `enable_step_mesh_setting`，固定用配置偏差值。

登记：`config/samples.yaml` 的 `M8.tessellation_deviation` 与 `M8.sha256`。
