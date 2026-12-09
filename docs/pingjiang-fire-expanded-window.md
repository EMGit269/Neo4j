# 平江扩展区火灾蔓延与古城消防 POI

## 当前版本 · 整个地图窗口

地图与图谱使用同一个 **0.883 km²** 显示窗口，共纳入 **1,406 栋建筑**。以轮廓在窗口内有正面积交集为入选条件，包含边缘露出一部分的建筑。射线计算使用各栋的完整源轮廓，页面仅在显示窗口边缘裁切。上一版 1,260 栋的建筑编号继续对应原建筑 ID，新增建筑从 `X1095` 编起。地图已移除原样区圆角框，消防设施图上的距离按当前窗口重算。 [当前地图](http://127.0.0.1:8778/index.html) · [当前图谱](http://127.0.0.1:8778/graph.html)

按两种材料假设重算了 **2,812 组**，Neo4j 回读确认 **22,869 条有向辐射边**。上一版 1,260 栋之间的直接辐射系数逐项复现。全窗口的传播结果允许经新增建筑继续传递。

**X0829 消防站**为用户补充的窗口内设施。地图位置取自对应 Rhino 建筑轮廓，正式站名、车辆出入口和运行状态待核。Neo4j 设施记录通过 `FIRE_FACILITY_LOCATED_IN_BUILDING` 关联既有建筑节点 X0829。此前的五条 OSM 设施记录继续按其原来源显示。 [X0829 设施详情](http://127.0.0.1:8778/graph.html?target=X0829&facility=building%3AX0829)

水域图层用于底图显示。河道带来的建筑间距和沿岸建筑遮挡体现在三维视线计算中。射线可穿过水面上方的空气，计算统一在地面截断向下的射线。水面吸热、蒸发冷却、风致烟气、飞火和消防取水均未纳入这一模型。 [射线计算定义](../src/urban_fabric/fire_links.py)

在项目根目录执行以下命令重建并启动当前版本。Neo4j 情景为 `fire_decay_pingjiang_frame_20261206_v1`。 [运行核验](../outputs/fire_decay_pingjiang_frame_20261206_v1/validation.json) · [Neo4j 回读](../outputs/fire_decay_pingjiang_frame_20261206_v1/neo4j-verification.json)

```bash
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 .venv/bin/python scripts/run_pingjiang_fire_expanded.py --full-frame
.venv/bin/python scripts/build_pingjiang_fire_decay_graph.py --directory outputs/fire_decay_pingjiang_frame_20261206_v1
.venv/bin/python scripts/serve_pingjiang_fire_decay.py --port 8778 --directory outputs/fire_decay_pingjiang_frame_20261206_v1
```

## 原平江研究窗口 · 1,260 栋

本次将模拟扩展到项目原定的平江研究窗口，WGS84 范围为东经 120.6244–120.6340、北纬 31.3107–31.3184，投影面积约 0.780 km²。按建筑轮廓内部代表点选入 1,260 栋，保留原 166 栋的 T 编号，新增 1,094 栋按原建筑 ID 顺序赋 X 编号。建筑采用原始完整轮廓与高度，窗口外 315 栋参与射线遮挡。平江窗口是项目研究边界，消防 POI 核查覆盖项目保存的苏州古城 OSM 窗口。 [原平江窗口配置](../configs/pingjiang-trial.yaml)

### 模拟

扩展实验采用来源几何、默认指数衰减和两种统一材料假设，枚举全部起火建筑，共 2,520 组。以每栋 4,096 条固定采样的射线重算，最大射程 60 米，得到 20,291 条有向辐射边。原样区内部的耦合矩阵与既有结果逐项一致。332 组原样区衰减记录用新稀疏求解实现复现，最大时刻误差约 `3.6 × 10⁻¹⁴` 模型单位。扩展区另抽查 32 组的累积暴露阈值，最大误差约 `2.7 × 10⁻¹⁵`。Neo4j 独立情景 `fire_decay_pingjiang_window_20261206_v1` 已回读 1,260 栋建筑、全部 2,520 组及 199,801 条激活记录。 [运行核验](../outputs/fire_decay_pingjiang_window_20261206_v1/validation.json) · [Neo4j 回读](../outputs/fire_decay_pingjiang_window_20261206_v1/neo4j-verification.json)

下表以同一栋 T147 作为起火源，数量为达到模型受热阈值的**新增栋数**。扩展后这个例子的早期计数相同，木结构情景的差异出现在更晚的时间段。 [扩展区逐栋结果](../outputs/fire_decay_pingjiang_window_20261206_v1/decay-summary.csv)

| 材料假设 | 范围 | 3 分钟 | 5 分钟 | 8 分钟 | 43.2 分钟 |
| --- | --- | ---: | ---: | ---: | ---: |
| 全木结构 | 原 166 栋 | 0 | 3 | 9 | 113 |
| 全木结构 | 扩展区 | 0 | 3 | 9 | 138 |
| 全砖混 | 原 166 栋 | 0 | 1 | 3 | 19 |
| 全砖混 | 扩展区 | 0 | 1 | 3 | 19 |

时间从指定火源达到峰值起计时，每模型单位约合 1.8 分钟，沿用木棚试验换算。计算采用无扑救的外部辐射情景，材料与阈值待核。模型高度 3–21 米均未经实测，175 栋轮廓和 50 对贴邻或重叠建筑存在来源几何待核项。扩展窗口外的建筑只作为遮挡体，边界外的进一步蔓延不在统计内。 [时间尺度](pingjiang-fire-source-decay.md#平江整栋火源衰减对照)

### 消防设施

对照 2026-11-23 原始 OSM XML、来源几何与既有排除表，找到以下 5 条消防设施记录。原通用 POI 规则把它们标为 `fire_facility` 后排除，因此功能 POI 层查不到。5 处都在原平江研究窗口外。最近的消火栓距原窗口约 166 米，因果巷消防救援站距原窗口约 517 米。距离由设施原始几何量到原窗口边界。 [原窗口点位地图](../outputs/fire_decay_pingjiang_window_20261206_v1/fire-facilities.html) · [原标签和坐标](../outputs/fire_decay_pingjiang_window_20261206_v1/fire-facilities.csv)

| 来源对象 | 源标签 | 距窗口约 |
| --- | --- | ---: |
| [苏州市姑苏区因果巷消防救援站](https://www.openstreetmap.org/way/1269048032) | `amenity=fire_station` | 517 米 |
| [未命名消火栓 11563362153](https://www.openstreetmap.org/node/11563362153) | `emergency=fire_hydrant` | 166 米 |
| [未命名消火栓 11563338572](https://www.openstreetmap.org/node/11563338572) | `emergency=fire_hydrant` | 880 米 |
| [未命名消火栓 5550556946](https://www.openstreetmap.org/node/5550556946) | `emergency=fire_hydrant`，柱式 | 1,527 米 |
| [未命名消火栓 13086375708](https://www.openstreetmap.org/node/13086375708) | `emergency=fire_hydrant`，柱式、人行道 | 2,664 米 |

这些是来源记录。窗口内的消防设施覆盖、微型消防站、车辆出入口、供水能力、值守和设施状态仍待核实。表中距离仅描述几何位置，实际救援用时需另按道路、停靠与铺带条件估算。

扩展图谱上方的「消防设施节点」可点开查阅原标签、OSM ID、位置与距离。Neo4j 使用 `FIRE_DECAY_RECORDS_FACILITY` 将 5 个 `FireFacilitySource` 节点归入同一扩展情景，已逐条回读。救援路径与供水关系待核实。 [图谱核验](../outputs/fire_decay_pingjiang_window_20261206_v1/neo4j-verification.json)

### 复现

在项目根目录运行。`--poi-only` 可单独重建消防设施核查地图与表格。

```bash
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 .venv/bin/python scripts/run_pingjiang_fire_expanded.py
.venv/bin/python scripts/build_pingjiang_fire_decay_graph.py --directory outputs/fire_decay_pingjiang_window_20261206_v1
.venv/bin/python scripts/serve_pingjiang_fire_decay.py --port 8780 --directory outputs/fire_decay_pingjiang_window_20261206_v1
```

已有扩展情景可用同一导入命令附加 `--facilities-only` 更新设施节点。用 `.venv/bin/python scripts/render_pingjiang_fire_decay_site.py --directory outputs/fire_decay_pingjiang_window_20261206_v1 --graph-only` 生成图谱页面。

[原窗口模拟地图](../outputs/fire_decay_pingjiang_window_20261206_v1/index.html) · [原窗口建筑图谱](../outputs/fire_decay_pingjiang_window_20261206_v1/graph.html) · [建筑 ID 表](../outputs/fire_decay_pingjiang_window_20261206_v1/selected-ids.csv)
