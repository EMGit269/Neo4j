# 苏州正式路网：重建、简化与验收

2026-11-25 已在当前古城区窗口运行正式流程，结果位于 `data/suzhou_old_city/roads/`。
从 OSM 原始节点身份恢复完整道路拓扑，保留桥隧层级、障碍/出入口节点、属性变化、平行边和分量。
建筑仍使用分缝修复后的 Rhino 轮廓；原建筑、POI、参考 SHP 文件 SHA-256 均未改变。

## 道路筛选纠正

初版错误地把 OSMnx walk 预筛作为完整道路底图的范围。虽然入选图简化后长度守恒，
但 `foot=no`、cycleway、motorway、private 等真实道路已经在入选前被排除。
根据用户截图反馈，本版改为**完整现状道路几何库存**：通行属性只影响模态视图，不删除道路实体。

共恢复 **167 条源 ways**（不是新增绘制），其中 cycleway 58 条、trunk_link 32 条、
trunk 20 条、secondary 17 条、primary 13 条，其余为高速/匝道及内部道路。
窗口内道路总长由 494.591 km 增至 **516.737 km**，包含缓冲区总长由 689.611 km 增至 738.450 km。
旧版全部 22,690 条入选源小线段仍在新版中，新增 1,206 条源小线段。
清洗街段增加 295 条；新增道路会在真实 OSM 交叉节点处分割原有街段，不能把街段增量当作源道路数。

原步行版节点/街段、来源表和报告保存在 `history/walk-only-20261125/`，供比较。
铁路、地铁轨道继续排除；100 个广场等面状 highway 对象另存为面/边界，不当作道路中心线；
4 条在建道路另存，不并入现状图。完整源 tags 和原几何仍在 source 台账。

## 数据口径与实际结果

使用现有江苏 PBF，快照为 **2026-11-23 00:34:06 UTC**，与当前 POI 同源。
PBF SHA-256：`d9eeb013ed47e05bf256f8ade774cd89a46375696d4591a6aea03f4f42df1a9d`。
窗口仍为模型 X=23000–29000、Y=0–5000，对应真实投影面积 31.6386 km²。
采用窗口文件中的完整 `UTM_Modified` 投影，中央经线 120.5445743°，外围缓冲 **500 m**。

| 检查项 | 实际结果（除特别标注外，包含缓冲区） |
|---|---:|
| 相交的完整 highway ways | 5,112 |
| 通过安装版本 OSMnx walk 过滤器的 ways | 4,841 |
| 完整现状道路 ways | 5,008 |
| 仅不符合 walk 口径的 ways | 271，其中 167 已恢复为道路、100 为面状空间、4 为在建道路 |
| 原始 OSM 节点 → 简化节点 | 21,953 → 6,841 |
| 原始物理小线段 → 合并街段 | 23,896 → 8,784 |
| 原始与简化后的连通分量 | 均为 92 |
| 相交于研究窗口的街段 | 6,805 |
| 窗口内裁切道路总长 | 516.737 km |
| 缓冲网络道路总长 | 738.450 km |
| 最大分量占窗口内道路长度 | 98.09% |
| 受保护的语义节点 | 683 |
| 平行端点对 / 自环 | 58 / 13，均保留 |
| 线端点与节点几何最大偏差 | 0 m |
| 原始线段来源覆盖 | 23,896 条，逐条且仅对应一个清洗街段 |
| 完整现状源道路覆盖 | 5,008 / 5,008 条 ways |
| 简化前后长度差 / 路径 Hausdorff 偏差 | 均为 0 m |
| 道路图导出 | 15,626 节点，41,977 关系 |

这些计数来自正式流程的 `summary.json`，**不能与旧 SHP 的端点诊断图直接作前后改善比较**。
数据快照、道路筛选口径和缓冲范围都不同；此前 1,573 个“严格端点分量”不是真实 OSM 拓扑分量。

## 流程与工具作用

1. **PyOsmium** 从经 SHA-256 核验的本地 PBF 提取与缓冲区相交的完整 highway ways，
   保存完整 tags、版本/时间和原始 node refs；BackReferenceWriter 补齐被引用节点。
   现状道路按物理线状对象入选；步行过滤结果单独作为属性，车行道、骑行道和内部道路均保留。
   按用户要求排除铁路、地铁等轨道线；检查当前 5,112 条 highway ways，没有混合 railway 轨道标签。
   正式街段不含轨道。道路平交道口、跨线桥和站内步行通道不因邻近铁路而删除。
2. **OSMnx** 读取未简化节点图。仅保留与缓冲区相交的小线段，同时保留边界外端点；
   即使两端均在缓冲区外，只要线段穿过缓冲区也保留，不生成虚构裁切节点。
3. 简化无语义的中间节点，形状顶点仍在线几何内。保留桥隧、layer、道路名称、道路等级、
   通行标签、车行单向源标签等变化点，以及 crossing、barrier、entrance、交通信号等语义节点。
   步行预筛属性的变化点也保留。
   不根据 XY 交叉或邻近距离连接道路，不聚合路口，不拉直环路，不删除小分量。
4. 每条原始物理小线段先赋稳定 ID，再跟随街段简化汇总，输出独立的 `source_membership` 表。
   逐街段核验源几何、源长度和语义变化；所有源线段必须恰好出现一次。
   另核验入选前的全量源 ways 覆盖，禁止用筛选后图的长度守恒代替数据选择完整性。
5. **GeoPandas / Shapely** 核验投影、几何、端点、长度、交叉及近距候选。
   **momepy.node_degree** 在保留 OSM ID 的图上计算节点度数。
   本轮没有直接使用按坐标构图的 gdf_to_nx，也没有对整张网运行 close_gaps/remove_false_nodes；
   原因与已完成的隔离试算见 [道路清洗核查](suzhou-road-cleaning.md)。
6. GeoPackage 写入读回核对 ID 和几何，GraphML 读回核对节点、边数和分量；
   Neo4j 格式导出再经过独立的端点、长度、关系引用检查及 dry-run。

## 待核问题与使用限制

- **87 条**“度数为 1 的节点距另一街段不超过 2 m”的候选关系，距离 0.071–1.942 m。
  其中 25 条涉及不同分量；21 条假设连接线接触建筑候选轮廓，1 条接触水系。
  这些是候选关系条数，不一定对应独立缺口；没有据此自动修补。
- **3 对**无桥隧/层级提示、也没有共享 OSM 节点的平面交叉，需对照影像或实地核查。
- **823 对**带桥隧/层级提示的平面交叉，保留为复核参照；标签不能代替高程实测。
- 保留 92 个分量，其中 77 个涉及研究窗口。部分可能是园林、院落内路网，
  也可能涉及 OSM 漏绘、过滤口径或边界截断；本轮没有逐一认定原因。
- 500 m 缓冲减少裁边影响，但没有完成缓冲尺度收敛试验；后续中心性或可达性需要单独讨论尺度。

**本成果是无向物理道路库存。** 默认包含现状道路、车行干道、骑行道、内部及受限道路，
不代表任何交通方式都可以通行。`walk_filter_accepted` 仅表示 OSMnx walk 预筛入选，
也不是经过核验的步行资格。地图可切换全部道路、步行预筛入选、步行预筛未入选三个视图。
`access`、条件通行、门禁、台阶、过街设施、营业时段与实际入口仍待核验。
无向库存图的 `oneway=False` 是建图设置；原 OSM 车行单向标签另存为 `oneway_osm`，
完整原始 tags 在 `source/ways.parquet`。驾驶与步行路由应另建方向及模式约束图。

与原 4,817 条 SHP 道路逐 ID 对照：4,691 条出现在正式图，86 条属于面状 highway，
另 40 个源 ID 不在当前 PBF 窗口提取结果中。对全江苏 PBF 复查，38 个 ID 不存在于该快照，
2 个位于当前缓冲区外；这是源 ID/年代/范围差异，不等于 40 条现实道路消失。
不把旧线直接吸附入新图。对照表为 `qa/reference_source_coverage.csv`，
全 PBF ID 复查记录为 `qa/reference_missing_pbf_lookup.json`。

建筑或水系与假设补路线的相交仅是复核线索，不能据此证明阻隔或允许跨越。
Rhino 建筑年份、位置与 OSM 之间仍有不确定性。邻近街段不等于建筑入口。

## 文件和复现

```bash
.venv/bin/python scripts/prepare_suzhou_roads.py --config configs/suzhou-road-network.yaml
.venv/bin/python scripts/render_suzhou_roads.py
.venv/bin/python scripts/render_osm_pois.py
.venv/bin/python scripts/render_building_pois.py
```

配置锁定当前 PBF 指纹；首次需已有该本地 PBF。本流程不会重新下载。
后续更换快照需明确修改配置，缓存按研究窗口、缓冲距离、PBF 指纹和过滤式区分。

主要成果：

- `street_nodes.parquet` / `street_segments.parquet`：正式拓扑表，含稳定 ID、component_id、米制长度。
- `suzhou_roads.gpkg`：窗口、缓冲、节点、街段、待核点和过滤道路，可直接在 GIS 打开。
- `source/ways.parquet`、`source/nodes.parquet`、`source/physical_links.parquet`：完整源标签与参考节点。
- `source_membership.parquet` / CSV：清洗街段 → 原始物理小线段 → OSM ways、首尾节点。
- `source/unsimplified.graphml`、`simplified_physical_centerlines.graphml`：简化前后图。
- `review_queue.parquet` / CSV / GeoJSON、`components.csv`：疑点与分量表。
- `restored_road_ways`：167 条恢复道路及源标签；`highway_areas`：另存的广场等面状空间。
- `excluded_from_physical`：面状空间/在建/轨道等未作为现状道路的记录及具体原因。
- `summary.json`、`manifest.json`、`qa/`：实测结果、来源与硬检查。
- `graph/`：道路专用 Neo4j 导入文件；study_area_id 为 `suzhou_old_city_roads_v1`，
  仅含 StudyArea、StreetNode、StreetSegment，避免与之后的建筑/POI 综合图混淆。

道路专用文件已完成验收与 dry-run，未单独写入数据库。
当前道路已连同建筑、POI、街块和来源对象实际导入研究区 `suzhou_old_city`，
并逐项回读通过；详情见 [综合图说明](suzhou-integrated-graph.md)。实际入口和功能认定仍保留待核。

本地查看：[路网与待核点地图](http://127.0.0.1:8766/suzhou_old_city/roads/map.html)。
同一页面默认叠加全部 1,785 条已筛选 POI，可按类别和名称筛选、点击查看来源。
POI 总开关在右侧图层面板；道路模式/名称筛选与 POI 独立，不改变已有 POI 或建筑映射数据。
原 POI 地图和建筑 POI 地图已使用完整道路街段作为背景，并保留原 SHP 对照入口。
历史配准地图继续保留原始道路来源，用于坐标恢复证据核对。
默认使用本地矢量背景，不显示在线底图中的轨道；可选 OSM 瓦片含其原生轨道内容，未修改瓦片。

官方方法依据：
[OSMnx 拓扑简化](https://osmnx.readthedocs.io/en/stable/user-reference.html#osmnx.simplification.simplify_graph)、
[PyOsmium BackReferenceWriter](https://docs.osmcode.org/pyosmium/latest/reference/Data-Writers/#osmium.BackReferenceWriter)、
[momepy node_degree](https://docs.momepy.org/en/stable/api/momepy.node_degree.html)。
© OpenStreetMap contributors，ODbL-1.0。
