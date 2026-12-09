# 苏州建筑、道路、POI、街块综合图

2026-11-25 已实际写入本地 Neo4j，研究区 ID 为 **`suzhou_old_city`**。
逐项回读核对节点和关系 ID、端点、属性、几何及经纬度，均通过。
没有删除其他研究区数据；道路单独的 `suzhou_old_city_roads_v1` 导出文件仍是历史参考，未重复导入。

## 当前实体和关系

| 实体 | 数量 | 原始 ID |
|---|---:|---|
| Building 建筑候选 | 21,827 | 原 `rhino:…` / `rhino:seam_merged:…` |
| StreetSegment 街段 | 8,784 | 当前清洗表的 `osm:segment:…` |
| StreetNode 道路节点 | 6,841 | `osm:node:…`，保留 OSM 节点身份 |
| POI | 1,785 | 原 `osm:node/way/relation:…` |
| Block 算法街块 | 894 | `suzhou:block:…`，规范化几何的确定性哈希 |
| SourceObject 来源对象 | 29,600 | Rhino 原组件、OSM way、去重前 POI 原对象 ID |
| StudyArea | 1 | `suzhou_old_city` |

总计 **69,732 个节点、260,763 条关系**。SourceObject 是溯源节点，不应当作额外建筑或场所计数。

| 关系 | 数量 | 解释 |
|---|---:|---|
| STARTS_AT / ENDS_AT / CONNECTS_TO | 各 8,784 | 道路真实 OSM 节点拓扑；连接投影按无向使用，非合法路由 |
| NEAR_STREET | 21,628 | 21,268 个建筑在 100 m 内的最近街段，精确等距全部保留 |
| POI_NEAR_STREET | 3,636 | 1,779 条 POI 按原始点/线/面几何寻找最近街段，精确等距全部保留 |
| POI_POINT_WITHIN_BUILDING | 263 | 点在建筑范围内的空间证据 |
| POI_AREA_OVERLAPS_BUILDING | 368 | POI 面与建筑重叠，含 5 条强几何匹配、363 条待核 |
| BUILDING_OVERLAPS_POI_SITE | 1,296 | 机构场地覆盖建筑候选，1,016 条有覆盖证据、280 条待核 |
| NEAR_BUILDING_CANDIDATE | 377 | 15 m 内邻近建筑候选，仅供复核 |
| IN_BLOCK | 24,197 | 建筑/POI 与街块的包含或重叠，保留跨块与边界候选 |
| BOUNDS_BLOCK | 6,135 | 地面道路中心线与算法街块边界共享长度 |
| NEAR_GEOMETRY | 73,279 | 20 m 内建筑面几何邻近，按无向使用 |
| DERIVED_FROM | 33,501 | 合并建筑、清洗街段、去重 POI 到来源对象 |
| PART_OF_DATASET | 69,731 | 数据集归属，含外围背景对象，不等于几何完全位于窗口内 |

**几何邻近不是入口或实际通行，空间匹配不是已核验的建筑功能。**
`access_verified`、`functional_assignment_verified`、`entrance_verified` 保持 false。
保留全部 1,785 条 POI 的原类别、标签、原几何和载体判读；观前街、山塘街等旅游景点
仍作为街道/街区载体，不新增到单栋建筑的功能归属。
原建筑、POI 和路网几何均未因映射移动或吸附；属性核验与人工补充应继续记录来源。

## momepy 街块怎么分

调用 **`momepy.enclosures`**，对象是道路围合街块；没有对当前含分缝/重叠待核的建筑
强行生成一栋一格的形态镶嵌，也没有把 `generate_blocks` 的镶嵌输入条件省略。

采用 500 m 缓冲区内的地面城市道路中心线和水面岸线围合。
地面道路等级为 motorway/trunk/primary/secondary/tertiary 及 link、residential、unclassified、
living_street、pedestrian。service、footway、path、steps、cycleway 等保留在完整路网，
本轮不作为街块切割线，避免内部车道和园路把首版街块切得过细。
bridge/tunnel 有效标记及非零 layer/level 街段不切地面街块；铁路/地铁轨道仍不纳入。
水面从陆地街块中扣除，因此桥面不会把河流空间当作陆地切割线。

缓冲区共 **894 个街块，627 个有面积落在研究窗口内**；其完整面积、窗口内面积分别保存。
101 个街块接触缓冲边界，可能不完整；50 个不足 100 m² 的街块保留并标记复核。
16 个不足 0.01 m² 的数值碎片另外保存，总面积仅 1.28×10⁻⁸ m²，不纳入街块计数。
除这些另存碎片外，街块并集与缓冲区陆地的覆盖验收通过，没有实体面积重叠。

这些结果是**算法街块，不是产权或规划地块**。道路以中心线切割，双线车道间可能形成窄条，
未绘制道路也会造成过大街块；路口路宽、桥下道路、隧道上方空间和道路/水系年份差异仍待核。
100 m² 是首轮复核阈值，没有按这个阈值删除街块。后续可对道路等级、缓冲尺度做敏感性比较。

建筑/POI 按原始几何记录所有实质交集及 `overlap_fraction`。
唯一最大覆盖比例至少为 0.5 时标 `primary_assignment=true`；等分跨块、边界点保留多个候选。
21,808 个建筑和 1,719 条 POI 有主街块归属；1 个建筑和 19 条 POI 没有陆地街块交集，
可能涉及水面、模型位置偏差或来源差异，未自动移点或强制归块。

## ID 和后续添加属性

每个实体同时保存：

- **`id` / `source_id`**：当前来源文件中的原始对象 ID，不重新编号。
- **`uid`**：`研究区::类型::原始ID`，Neo4j 唯一约束和 MERGE 键。
- **`entity_uid`**：类型与原始 ID 的确定性 UUID5，供跨文件属性表引用。
- 合并建筑的 `source_ids_json`、POI 的 `member_osm_uids`、街段的 `source_link_id` 等仍保留。
  `DERIVED_FROM` 可进一步找到原组件/OSM way/去重原对象。

这些 ID 在相同对象和处理输入下可重复生成。街段或街块几何改变、建筑重新合并时，
派生 ID 可能变化；跨版本追加属性应同时保存原来源 ID 和谱系，不能假定派生哈希永久不变。
Neo4j 内部 `id()` / `elementId()` 不作为长期业务键。

全部节点对照表为 `data/suzhou_old_city/integrated/id_registry.csv`，列含 uid、label、source_id、
entity_uid、name。可先导出目标 ID，整理属性，再按 uid 追加；SourceObject 也可记录原组件的属性。
现有导入默认 MERGE + `SET +=`，重复导入不会删掉额外自定义属性；已有同名源属性会按输入覆盖。
建议研究附加属性以 **`user_`** 前缀命名，避免与源字段冲突。不要用 replace 模式来追加属性。

```cypher
// Neo4j Browser 参数：替换为 ID 对照表中的实际 uid
:param object_uid => 'suzhou_old_city::POI::osm:node:566899800'

MATCH (n:UrbanEntity {uid:$object_uid})
RETURN labels(n), n.source_id, n.entity_uid, n.name;

// 按 uid 增加自定义属性，不改变 ID、几何或源类别
MATCH (n:UrbanEntity {uid:$object_uid})
SET n.user_review_note = '待现场核验', n.user_reviewed = false
RETURN n.uid, n.user_review_note;
```

也可用 `(study_area_id, source_id)` 加具体标签定位，数据库已有组合索引。
同一个 OSM 对象可以同时是 POI 和 SourceObject，需指定标签，或直接使用唯一 uid。
批量追加属性的参数化示例和空间查询见 `cypher/suzhou-integrated.cypher`。

## 文件、复现和数据库验收

```bash
# 使用当前道路和已有建筑/POI映射，重新生成街块及综合图文件
.venv/bin/python scripts/prepare_suzhou_graph.py
# 默认 upsert，不删除其他数据；导入后逐项回读验证
.venv/bin/python scripts/import_suzhou_graph.py
.venv/bin/python scripts/render_suzhou_roads.py
```

配置：[suzhou-integrated-graph.yaml](../configs/suzhou-integrated-graph.yaml)。
所有源数据指纹、道路来源记录、POI 映射记录和参数写入 graph/metadata.json。
代码验证最近街段距离与 momepy 输出一致；精确等距保留全部关系，不任意挑选。
导入前独立检查几何、端点、距离、重叠面积和街块比例；导入后读取所有节点与关系检查属性，
报告为 `graph/neo4j-verification.json`。重复导入与额外属性保留另有真实数据库集成测试。

注意：重新生成文件会把本地 summary 的导入状态重置；需重新导入/回读才能确认新的图文件与数据库一致。
导入分批事务，整图并非原子快照；未来更新来源时需显式处理已退休对象，默认 upsert 不删除它们。

本地文件 `data/suzhou_old_city/integrated/`：

- `blocks.parquet`、`blocks_wgs84.geojson`、`suzhou_blocks.gpkg`：完整街块。
- `block_road_barriers.parquet`、`block_numerical_artifacts.parquet`、`block_report.json`：切割依据与数值审计。
- `building/poi_street_relations.*`、`building/poi_block_relations.*`：映射台账。
- `id_registry.*`：全实体 ID 对照；`road_source_membership.csv`：原始小线段到街段的对应。
- `graph/`：节点、关系、导入和数据库回读报告；`summary.json`：实际结果。

[综合地图](http://127.0.0.1:8766/suzhou_old_city/roads/map.html?v=integrated) 默认保留全部 POI，
提供街块图层和对象 ID 弹窗。[Neo4j Browser](http://127.0.0.1:7474/browser/) 连接本机服务，
认证使用现有私有配置，未写入文档或仓库。

本次读取了已安装 momepy 0.11.0 官方接口说明与实现：
[enclosures](https://docs.momepy.org/en/stable/api/momepy.enclosures.html)、
[generate_blocks](https://docs.momepy.org/en/stable/api/momepy.generate_blocks.html)、
[get_nearest_street](https://docs.momepy.org/en/stable/api/momepy.get_nearest_street.html)。
OSM 数据 © OpenStreetMap contributors / ODbL；Rhino 模型与高度的原有不确定性继续保留。
