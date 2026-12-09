# 平江全窗口消防站到达时间

采用火灾图谱全窗口的 1,406 栋建筑及其原 ID。起点取既有消防清单中的两处消防站。因果巷消防救援站在窗口西侧，来源是 OSM way 1269048032。X0829 由使用者补充，站名、出车口及在岗状态待核。四处消火栓未列为出发点。水面吸收与反射见原独立实验。 [水面对照](pingjiang-fire-water.md) · [现有消防点](../outputs/fire_decay_pingjiang_frame_20261206_v1/fire-facilities.csv)

## 街道尺度与路径计时

从清洗路网的原 OSM 小线段构图，映射回正式街段 ID。每个小线段按最长约 12 m 及接驳位置拆分，保留 OSM 节点、原始单行方向、平行道路及桥隧标签。车行与摩托车遵循 OSM 单向标签和相应通行标签，步行通常双向。台阶只纳入步行，缺乏允许机动车标签的步行巷、骑行道和步道只按步行检验。保守处理缺少通行依据的闸门和条件限行。带桥梁标签的路段可跨水。

以道路中心线到周边建筑和非桥梁处水域的最小间距乘二，得到该路段的居中可容纳宽度代理值。有宽度、估计宽度或适用限宽标签时再取较小值。10,481 条小线段中只有 13 条有数值宽度标签，42 条有数值估计宽度标签。代理值受中心线偏移、建筑模型配准以及 OSM 缺失影响。车道实际宽度、净空、转弯、路侧障碍和现场权限待核。

| 方式 | 居中通行宽度假设 | 路段速度假设 |
| --- | ---: | --- |
| 消防车辆 | ≥4.0 米 | 按 4、5、7 米对应 10、20、30 km/h，支路上限 20 km/h |
| 摩托车 | ≥1.5 米 | 按 1.5、2.5、4 米对应 8、15、25 km/h，支路上限 15 km/h |
| 步行 | ≥0.9 米 | 3.6 km/h，台阶 2.4 km/h |

宽度是这次试算选定的总通行包络，速度是分档的情景输入。可解析的 OSM 限速作为车行速度上限。敏感性表另算车辆 3.5/4.5 m、摩托车 1.2/1.8 m、步行 0.75/1.2 m。 [参数文件](../configs/pingjiang-fire-travel.yaml) · [宽度敏感性](../outputs/fire_travel_pingjiang_frame_20261207_v1/width-sensitivity.csv)

从消防站边界选择最邻近且符合该方式条件的道路出发代理点。因果巷站的代理点离站界约 5.9 m，X0829 的代理点接到卫道观前，距其模型边界约 26.2 m。建筑端在其轮廓 35 m 内检查近路位置，剔除穿过建筑或水域的接驳线，再选择该站可达的最近临街代理点。出发与到达的接驳线仅用于选点。用 NetworkX Dijkstra 计算选中端点之间的最短路网时间，每段时间等于米制长度除以该段假设速度，汇总为分钟。实际出车口和入户门、接警出动、路口等待、车后换步行及部署时间均待另计。 [交互地图](http://127.0.0.1:8781/) · [逐栋时间与原道路 ID](../outputs/fire_travel_pingjiang_frame_20261207_v1/routes.csv)

## 计算结果

| 站点 | 消防车辆 | 摩托车 | 步行 |
| --- | ---: | ---: | ---: |
| X0829 | 31 栋 / 0.24 分 | 431 栋 / 4.24 分 | 640 栋 / 13.89 分 |
| 因果巷 | 182 栋 / 4.22 分 | 431 栋 / 5.57 分 | 640 栋 / 33.16 分 |

单元格为有模型时间的建筑数与该组时间中位数。X0829 站点本身计为同址 0 分。两站合计按建筑去重，消防车辆 213 栋、摩托车 431 栋、步行 640 栋。全体 1,406 栋中有 640 栋在至少一种条件下得到时间，766 栋保留缺失状态。529 栋在筛选范围内缺少不穿障碍的临街代理点。其余未求得时间的建筑拥有候选点，原因包括道路尺度或通行标签，以及符合条件的道路在图上不连通。当前路网的间断和数据缺项影响这些数量。 [汇总表](../outputs/fire_travel_pingjiang_frame_20261207_v1/summary.csv)

每种方式均独立出发并到达临街代理点。表中三种方式分别使用各自的道路和端点资格，不能直接把不同组的中位数理解为同一栋建筑的节省时间。地图按站点和方式显示全量建筑，点击建筑或输入编号可查看同栋的三种结果。

## 核验与复现

检查了 8,436 条站点、方式和建筑组合的唯一性及状态。其中 2,352 条有路网几何，逐条验证原路段衔接、耗时累加和路径长度，另外三条为 X0829 同址。31 条车行路线超出 800 m 外围范围，已利用 1,400 m 背景完成计算，所有得到的路径距该背景外界至少约 241 m。Neo4j 在独立情景下逐条回读 8,436 条路线关系及其原设施与建筑端点。 [绘制路径的 GeoParquet](../outputs/fire_travel_pingjiang_frame_20261207_v1/route-lines.parquet) · [输入指纹与校验](../outputs/fire_travel_pingjiang_frame_20261207_v1/validation.json) · [Neo4j 回读](../outputs/fire_travel_pingjiang_frame_20261207_v1/neo4j-verification.json)

在项目根目录运行。

```bash
OPENBLAS_NUM_THREADS=1 .venv/bin/python scripts/run_pingjiang_fire_travel.py
.venv/bin/python scripts/render_pingjiang_fire_travel.py
.venv/bin/python scripts/import_pingjiang_fire_travel.py
.venv/bin/python -m http.server 8781 --bind 127.0.0.1 --directory outputs/fire_travel_pingjiang_frame_20261207_v1
```

按建筑编号在 Neo4j 查看该站与建筑之间的各方式结果。

```cypher
MATCH (s:FireTravelScenario {uid:'fire_travel_pingjiang_frame_20261207_v1'})
      -[:FIRE_TRAVEL_USES_FACILITY]->(f:FireFacilitySource)
      -[r:FIRE_TRAVEL_TO {scenario_id:s.uid}]->(b:FireDecayBuilding {target_id:'X0847'})
RETURN f.name AS station, r.mode AS mode, r.status AS status,
       r.seconds / 60.0 AS minutes, r.route_m AS length_m, r.segment_ids AS street_segments
ORDER BY station, mode
```
