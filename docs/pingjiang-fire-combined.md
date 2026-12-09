# 平江消防车或摩托车接跑步的最短到达时间

两座消防站分别计算两种组合。目标沿用平江火灾图谱全窗口 1,406 栋建筑。X0829 消防站位于同编号建筑，站点到本建筑记 0 分。另一个出发点为因果巷消防救援站。 [逐栋组合路径地图](http://127.0.0.1:8782/index.html)

## 计算规则

每栋建筑按建筑轮廓与道路中心线之间的最短距离，映射到四组方案均能进入的跑步路网的最近位置。四组方案使用同一个投影点，便于按同一终点比较。原清洗道路的最近街段 ID 和距离同时列出供核对。求解允许跑到街段中的准确投影点，并且按实际通过的长度累计时间。

总时间由三段组成。第一段从消防站附近的道路出发代理点开始，沿车辆或摩托车网络行驶。第二段是在同一道路拓扑节点下车转跑，假设消防车 30 秒、摩托车 15 秒。第三段沿跑步网络到建筑对应的最近道路投影点，再把到建筑轮廓的直线距离 ÷ 1.5 m/s 计入末段时间。末段是几何估算，实际通行和建筑入口待核。站内出动、代理点之前的接驳以及器材部署时间均在计时范围外。

消防车、摩托车的通行宽度与速度沿用上一轮。跑步最小宽度假设 0.9 m，低于 1.5 m 的可通行路段按 5.4 km/h，达到 1.5 m 的路段按 7.2 km/h，台阶按 3.6 km/h。约每 12 m 或源路网节点可检验一次下车位置，高速和快速主干道路段、环岛、桥隧上的到达边不用于下车。下车点是交通和几何约束下的代理点，停车位置和下车耗时均待现场核验。 [参数](../configs/pingjiang-fire-combined.yaml) · [原车行规则](pingjiang-fire-travel.md)

对每种组合，在全体可用下车点上最小化「行驶时间＋下车时间＋跑步时间」。求解先计算行驶最短路，再用各下车点的最早到达时间作为跑步图的初值。双层有向图按节点独立复算，对照四组跑步网络的所有可达节点。

## 全窗口结果

| 出发站点 | 消防车＋跑步中位数 | 摩托车＋跑步中位数 | 逐栋取最快的中位数 | 最快组合 5 分钟内 |
| --- | ---: | ---: | ---: | ---: |
| X0829 | 7.52 分 | 4.67 分 | 4.67 分 | 824 栋 |
| 因果巷 | 6.57 分 | 6.83 分 | 6.33 分 | 254 栋 |

地图默认的「最快组合」对每栋建筑比较两座站的四个方案，显示用时最短的路线。点选建筑可查看两站各自最快的方式、时间和差值。全窗口逐栋取两站最快，中位数为 4.47 分钟，P90 为 5.66 分钟，1,025 栋在 5 分钟内。X0829 在 925 栋中用时最短，因果巷在 481 栋中用时最短。 [两站逐栋对照](../outputs/fire_combined_pingjiang_frame_20261207_v1/fastest-two-stations.csv)

四组都得到 1,406 个时间。离路距离中位数 19.0 m，P90 为 57.2 m，最大 117.0 m。共 763 栋的末段映射触发几何复核标记，其中 701 栋穿过其他建筑轮廓，164 栋接触水体，41 栋落在有高差待核的桥隧道路，4 栋道路与其轮廓接触或重叠。类别可重合。这些建筑仍有数字，数字包含直线代理耗时。地图用红色标识所选建筑的待核末段。 [最近道路与距离](../outputs/fire_combined_pingjiang_frame_20261207_v1/nearest-street.csv) · [每站最快组合](../outputs/fire_combined_pingjiang_frame_20261207_v1/fastest-by-station.csv)

检查了全部 5,624 条记录以及 5,622 条非同址路径的几何衔接和分段时间。Neo4j 使用独立情景 `fire_combined_pingjiang_frame_20261207_v1`，已逐条回读。 [逐栋明细](../outputs/fire_combined_pingjiang_frame_20261207_v1/routes.csv) · [双层图复核与输入指纹](../outputs/fire_combined_pingjiang_frame_20261207_v1/validation.json) · [Neo4j 核验](../outputs/fire_combined_pingjiang_frame_20261207_v1/neo4j-verification.json)

## 步行巷摩托车应急情景

基线的摩托车网络主要按 OSM 车行道类别和机动车通行标签筛选，步行街、步道和小径需要明确允许机动车的标签才会入图。应急情景 `fire_combined_pingjiang_frame_20261207_v2` 对这三类道路补做尺度检验。道路中心线到两侧障碍的最小距离取两倍估算可容纳宽度，再受来源数值宽度和限宽约束。在模型宽度至少 1.5 m、道路及节点无明确限行或障碍记录的情况下，将相应路段纳入，试算速度上限 8 km/h。筛选排除了标记为人行道、过街通道、安全岛、室内和台阶的候选，保留原道路单向条件。宽度与速度属于模型假设，转角、桩栏、路面和应急通行权限还需现场核验。 [应急情景配置](../configs/pingjiang-fire-combined-emergency.yaml)

含外围路网的计算区域共有 4,852 段几何片段符合新增条件，涉及 652 条正式街段。两版使用相同的起点和建筑投影点。X0829 与因果巷的摩托车组合分别有 277 栋和 140 栋用时缩短。两站四方案取最短时，有 208 栋缩短，最大约 19.6 秒，5 分钟内由 1,025 栋增至 1,028 栋。 [应急情景地图](http://127.0.0.1:8783/index.html) · [新增片段与原街段 ID](../outputs/fire_combined_pingjiang_frame_20261207_v2/emergency-street-pieces.parquet) · [与基线逐栋比较](../outputs/fire_combined_pingjiang_frame_20261207_v2/baseline-comparison.csv) · [Neo4j 核验](../outputs/fire_combined_pingjiang_frame_20261207_v2/neo4j-verification.json)

## 建筑接驳复核

接驳复核情景 `fire_combined_pingjiang_frame_20261207_v3` 在 35 m 内检查已连通、可跑步的原街段。候选点包括街段最近投影和片段的端点及四分点。选择到建筑轮廓距离最短且通过几何筛查的候选，剔除穿入其他建筑轮廓、触及水体或桥隧高差待核的直线接驳。由此得到 807 栋有通过筛查的接驳，599 栋末段待核。每栋均保留几何最近的原街段、距建筑的距离，以及两座站各方案到最近连通路网参考点的用时。几何筛查仍依赖建筑轮廓和水域覆盖，出入口与通行许可待核。 [接驳复核地图](http://127.0.0.1:8784/index.html) · [逐栋映射](../outputs/fire_combined_pingjiang_frame_20261207_v3/nearest-street.csv)

截图中的 X0403 距大新桥巷约 3.6 m。该处属于当前两站跑步模型中的断开路段，大新桥巷的部分模型中心线穿入建筑轮廓。上一轮改选了距建筑 91.3 m 的大柳枝巷，直线接驳跨水并进入其他建筑轮廓。本轮将其标为末段待核，并在地图用蓝点标记大新桥巷的几何最近点。 [查看 X0403](http://127.0.0.1:8784/index.html?building=X0403) · [四组路线与参考时间](../outputs/fire_combined_pingjiang_frame_20261207_v3/routes.csv) · [Neo4j 核验](../outputs/fire_combined_pingjiang_frame_20261207_v3/neo4j-verification.json)

## 路网连通性检验

原始 OSM 和清洗后的源路网都保有大新桥巷的连接。X0403 附近 36 个跑步网络节点组成的局部分量由 0.90 m 居中净宽筛查切开。保留的 OSM 中心线向东累计约 44.7 m 与 Rhino 建筑轮廓叠压。向西通往平江路桥梁的原始路径也有桥头、巷口宽度小于 0.90 m 的片段。含外围背景的运算区域共记录 500 条正式街段存在地面中心线与建筑轮廓线状交集，图上可开启红色叠压图层。道路和建筑数据的相对位置待核。 [叠压位置及来源 ID](../outputs/fire_combined_pingjiang_frame_20261207_v4/road-building-overlaps.parquet)

另按 0.50 m 单人通行包络试算。0.50 至 0.90 m 的街段以 3.6 km/h 计时，继承原道路连接与桥梁标签。保留 0.90 m 情景下的全部既有跑步边，纳入 353 个符合条件的窄街段片段。宽度扫描中，0.55 m 仍无法接通 X0403，0.50 m 时可沿西侧现有桥梁恢复接驳。X0403 经约 25.1 m 窄段后可接到大新桥巷，末段接驳约 3.6 m。两站四方案最短为因果巷站的消防车加跑步，约 7.25 分钟。0.50 m 是单人敏感性参数，携装及现场净宽待核。全区有接驳结果的建筑由 807 栋增至 871 栋，535 栋仍需核验末段。 [X0403 路线与图层](http://127.0.0.1:8785/index.html?building=X0403) · [两档逐栋比较](../outputs/fire_combined_pingjiang_frame_20261207_v4/connectivity-comparison.csv) · [Neo4j 核验](../outputs/fire_combined_pingjiang_frame_20261207_v4/neo4j-verification.json)

## OSM 路网优先情景

若原始 OSM 地面街段存在连续节点关系，且同一原始小线段有建筑轮廓叠压记录，试算时允许将因 Rhino 建筑净距筛查丢失的跑步片段接回原路网。筛查保留来源限宽、水域、桥隧、明确限行与节点障碍，以及建筑末段接驳的穿障碍检查。恢复片段按 3.6 km/h 估算，图上用红色虚线标出，相应最小净宽仍待核。消防车与摩托车沿既有通行网络求解。 [情景参数](../configs/pingjiang-fire-combined-osm.yaml)

以同样的 0.90 m 跑步包络作为对照，恢复了 880 条原始小线段上的 4,210 条有向跑步边。有完整模拟路线的建筑从 807 栋增至 1,046 栋，其中 379 栋的两站最快路线采用了至少一段此类叠压疑点道路。X0403 接大新桥巷，离路 3.6 m。最快组合为 X0829 消防站的摩托车加跑步，约 3.44 分钟，包含约 87.6 m 依赖 OSM 连通假设的路段。 [X0403 路线](http://127.0.0.1:8786/index.html?building=X0403) · [两站逐栋结果](../outputs/fire_combined_pingjiang_frame_20261207_v5/fastest-two-stations.csv) · [Neo4j 核验](../outputs/fire_combined_pingjiang_frame_20261207_v5/neo4j-verification.json)

灰色建筑可查看两站到连通路网参考点的车行和跑步路线。下车点用橙圆标记，路线终点用深青色方点标记。360 栋共四种站点和出行方式组合，复核的 1,440 条路线沿用原参考点和到点时间。 [示例 T127](http://127.0.0.1:8786/index.html?building=T127) · [参考路线几何](../outputs/fire_combined_pingjiang_frame_20261207_v5/reference-route-lines.parquet)

OSM 路网优先情景在 Neo4j 中通过 `FIRE_TRAVEL_FASTEST_TO` 关联各建筑。每栋楼的记录可按 `route_uid` 查到选中的站点与出行方式。1,046 栋保存到建筑的估算时间 `rescue_seconds`。360 栋的末段待核，保存 `reference_road_seconds` 和剩余的直线距离 `reference_gap_m`。 [查询示例](../cypher/pingjiang-fastest-rescue.cypher) · [逐栋回读记录](../outputs/fire_combined_pingjiang_frame_20261207_v5/neo4j-fastest-rescue-verification.json)

## 复现

在项目根目录运行。

```bash
OPENBLAS_NUM_THREADS=1 .venv/bin/python scripts/run_pingjiang_fire_combined.py
.venv/bin/python scripts/render_pingjiang_fire_travel.py --combined
.venv/bin/python scripts/import_pingjiang_fire_travel.py --combined
.venv/bin/python -m http.server 8782 --bind 127.0.0.1 --directory outputs/fire_combined_pingjiang_frame_20261207_v1
```

已有路线结果可以用 `.venv/bin/python scripts/run_pingjiang_fire_combined.py --compare-only` 单独重建两站对照表。

复现应急情景时，在已生成基线的项目目录执行。

```bash
OPENBLAS_NUM_THREADS=1 .venv/bin/python scripts/run_pingjiang_fire_combined.py --emergency-pedestrian
.venv/bin/python scripts/render_pingjiang_fire_travel.py --emergency-pedestrian
.venv/bin/python scripts/import_pingjiang_fire_travel.py --emergency-pedestrian
.venv/bin/python -m http.server 8783 --bind 127.0.0.1 --directory outputs/fire_combined_pingjiang_frame_20261207_v2
```

复现接驳复核情景。

```bash
OPENBLAS_NUM_THREADS=1 .venv/bin/python scripts/run_pingjiang_fire_combined.py --screen-frontage
.venv/bin/python scripts/render_pingjiang_fire_travel.py --screen-frontage
.venv/bin/python scripts/import_pingjiang_fire_travel.py --screen-frontage
.venv/bin/python -m http.server 8784 --bind 127.0.0.1 --directory outputs/fire_combined_pingjiang_frame_20261207_v3
```

复现单人窄段试算前先生成接驳复核情景。

```bash
OPENBLAS_NUM_THREADS=1 .venv/bin/python scripts/run_pingjiang_fire_combined.py --narrow-running
.venv/bin/python scripts/render_pingjiang_fire_travel.py --narrow-running
.venv/bin/python scripts/import_pingjiang_fire_travel.py --narrow-running
.venv/bin/python -m http.server 8785 --bind 127.0.0.1 --directory outputs/fire_combined_pingjiang_frame_20261207_v4
```

复现 OSM 路网优先情景。

```bash
OPENBLAS_NUM_THREADS=1 .venv/bin/python scripts/run_pingjiang_fire_combined.py --osm-overlap
.venv/bin/python scripts/render_pingjiang_fire_travel.py --osm-overlap
.venv/bin/python scripts/import_pingjiang_fire_travel.py --osm-overlap
.venv/bin/python scripts/import_pingjiang_fastest_rescue.py
.venv/bin/python -m http.server 8786 --bind 127.0.0.1 --directory outputs/fire_combined_pingjiang_frame_20261207_v5
```
