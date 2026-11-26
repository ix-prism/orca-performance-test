# M8 STEP 源文件（B-rep 装配）

STEP 承载精确 B-rep 几何，无法由网格脚本合成（需要 CAD 内核）。采集方式：
1. 从 CAD（SolidWorks/Fusion/Creo）导出一个几十个零件的中等复杂度装配体，
   含孔/圆角/曲面特征（纯方块装配体细分压力不足）；
2. 放到本目录命名 M8_assembly.step；
3. 在 Orca 导入确认可打开，记录导入时的曲面细分偏差设置；
4. 在 config/samples.yaml 登记 sha256 与 tessellation_deviation。
