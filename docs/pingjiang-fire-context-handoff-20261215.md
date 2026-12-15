# 平江项目交接与 Codex 上下文 · 2026-12-15

## 使用说明

本次 [GitHub Release](https://github.com/EMGit269/Neo4j/releases/tag/pingjiang-fire-20261215) 汇集 12 月 9 日研究包与 12 月 14 日联合分析。代码分支为 `codex/pingjiang-fire-20261215`。[研究问答节选](pingjiang-fire-codex-conversation-20261215.md)保留按日期整理的技术讨论，去除了私有链接、工具记录和本机信息。早期截图未归档。

先阅读[恢复说明](pingjiang-fire-release-20261215.md)、[研究背景](pingjiang-fire-codex-context.md)与[联合筛选报告](pingjiang-fire-rescue-screening.md)，再查看相应方法、数据和限制。12 月 9 日基础版本保留在 `codex/pingjiang-fire-20261209` 和同名日期的 Release 中。

## 研究演进和用户确认的方向

平江研究先从小范围消防救援与急救几何预实验开始，逐步加入建筑形态调整、火灾蔓延实验、纯图结构展示、火灾与路径地图、路网出行组合，以及当前的建筑筛选。展示采用完整平江矩形窗口，不用旧旅游试验的随机用途、居民、保护或成本字段充当事实。建筑与图关系继续使用原 Rhino ID 和 T/X 展示编号。

用户明确选择分别计算全砖混与全木结构两种对照情景。二者是统一情景假设，不是逐栋建筑材料标注。多次要求火灾和图结构能任意按起火楼查询、道路展示实际救援行程、两处消防站比较、连通问题直接显现。敏感数据均不得自动写回、清理、提交、推送或覆盖原结果。

## 当前新增成果

**2026 年 12 月 14 日联合分析**把 12 月 6 日全窗口指数衰减图谱与 12 月 7 日 v5 最短组合路线逐栋连接，面积 0.883 km²，共 1,406 栋建筑、22,869 条有向潜在辐射边、2,812 组火源和统一材料情景、222,566 条含起火楼的激活记录，覆盖 3、5、8 模型分钟与观察上限。全量交互地图和 PNG/PDF 汇报图见第 03 卷。

5 模型分钟下，波及数量第 80 百分位的砖混分界为 3 栋、木结构为 5 栋。1,046 个到楼时间完整的对象，其第 80 百分位为 327.812 秒，约 5 分 28 秒。交叉名单是 47 栋同时满足两项，131 栋波及多但到达较快，77 栋波及多但接驳待核。进一步在 3、5、8 分钟以及 v3、v5 路网都入选的仅 6 栋。固定 5 个模型分钟并提高至第 90 百分位后，v3 和 v5 均过线的有 4 栋。其中 X0497 和 X0659 也在上述 6 栋之内。47 栋中，38 条路径依赖 OSM 原始连通下的道路/建筑叠压假设。故这是筛查和踏勘排序，不能当作真实事故风险等级或路网建设收益结论。

初步可执行的现场事项是先核查 X0497、X0659 共用的模拟下车点及两栋的携装备行路线、真实入口与门禁，再对其他叠压依赖路径作现场确认。地图可以选任一建筑、切换砖混/木结构和 3/5/8 分钟，查看蔓延范围、图谱出入边、两站最佳组合及路线。77 栋接驳待核楼没有伪造到楼时间，单独列出参考道路时间和离楼距离、几何冲突。

复核采用有日期的原始图谱快照和路线结果，没有实时读取或写入 Neo4j。输入文件 SHA-256 在 `outputs/fire_joint_screening_20261214_v1/audit.json`。筛选脚本重新运行后新旧 CSV、审计和交互 HTML 字节一致。相关测试 32 项通过。

## 既有实验和入口

| 主题 | 主要成果 |
|---|---|
| 早期救援小范围优化 | `docs/pingjiang-rescue-preexperiment-results.md`、`outputs/rescue_prestudy_20261201_v1/`。首轮 166 栋，枚举、S0–S3、瓶颈、通道和设施动作、失败分析、几何核查及八图报告。 |
| 四类建筑形态动态规划 | `docs/pingjiang-rescue-dynamic-results.md`、`outputs/rescue_dynamic_20261201_v1/`，覆盖束搜索、UCT MCTS、NSGA-II、OR-Tools CP-SAT。几何和改造许可待核。 |
| 几何辐射及形态特征 | `docs/pingjiang-fire-links-results.md`、`docs/pingjiang-fire-morphology-results.md`，有向射线图、全建筑查询、基本形态与立面整理、射线密度研究。 |
| 全窗口指数衰减图 | `docs/pingjiang-fire-source-decay.md`、`docs/pingjiang-fire-expanded-window.md`，1,406 栋和逐个起火点的砖混/木结构情景，带独立图数据库情景及日期回读。 |
| Himoto 与 Tanaka (2008) 子模型 | `docs/pingjiang-fire-himoto-experiment.md`、`outputs/fire_himoto_pingjiang_20261207_v1/`，T147 假设工况下视角系数辐射、窗外火焰、羽流和条件飞火。并非完整室内时间推进或全窗口多火源蔓延。 |
| 水面光学作用 | `docs/pingjiang-fire-water.md`、`outputs/fire_water_pingjiang_frame_20261206_v1/`，Hale 与 Querry 的光学参数、吸收和一次反射实验。不是水体灭火。 |
| 道路时间及图谱展示 | `docs/pingjiang-fire-combined.md`、`outputs/fire_combined_pingjiang_frame_20261207_v5/`、`outputs/pingjiang_fire_workspace_20261207_v1/`，包含两站车辆/摩托转跑步、路线分段、道路叠压与最新版三页工作区。 |
| 整体规划草案 | `docs/pingjiang-rescue-preexperiment-plan.md`。定位、数据、规则与交付的原始任务书。 |

具体脚本见 `scripts/`。火灾和道路参数见 `configs/`。图数据库模式及限定导入查询见 `cypher/`。

## 重要方法限制

- **火灾传播图**：依据几何可见性与既定材料假设计算；局部高度、房间内热释放、真实窗洞、实际墙体与燃料、真实点燃时间和消防干预均不完整。每个模型时间单位约 1.8 分钟的展示换算借用 NIST 木棚试验半衰期，不是平江实测校准。默认外部辐射不足以预测真实建筑着火概率。
- **Himoto 研究**：部分公式复算了外部作用；室内质量/能量平衡、实际窗洞、解热/燃烧历史和连续触发仍待接入。不能用它代替完整动态火灾模型。
- **救援路径**：结合 OSM 两站与车辆/摩托转跑步路线。1,046 栋含几何代理外缘到楼路径，360 栋只到道路参考点。后者留空不代表没有现实可达路线。运行条件、出动/布置、道路净宽、停车、装备负荷、院墙和门禁、道路通行权均待实测。
- **更新建议**：图纸形态/路径候选是可以重跑的预实验情景。不得冒称合规的防火组团、正式改造许可或真实城市设计决策。保护属性、经济成本与人口等字段缺实证时保持未知。
- **GitHub 归档**：全量包按名称、文件数和 SHA-256 分包。浏览器源截图不在当前文件系统，文字问答记录照常存档。归档中的 OSM 消防设施 XML 仅保留五条消防设施要素并移除编辑者元数据，其余清洗和来源记录保留。

## 新对话接续提示

```
请继续平江片区火灾、图谱和救援可达研究。先阅读 docs/pingjiang-fire-context-handoff-20261215.md、docs/pingjiang-fire-codex-context.md 和对应方法报告，查看 Git 状态及数据包清单。按用户任务推进到可复现结果。保留 Rhino 和城市图谱原始 ID、米制 CRS、建筑主体和旧情景。统一材料仍是砖混与木结构两种假设。未实测的材料、窗洞、入口、院墙、设施状态、通行许可、保护与成本一律保留未知或假设。任何图数据库写入使用隔离 scenario_id 并只做限定查询和回读。禁止删除、覆盖、提交或推送旧成果，除非用户当次明确授权。
```

## 复现 12 月 14 日筛查

要求有 Python 3.12 和项目依赖。下列命令在解压后的项目根目录运行：

```bash
PYTHONPATH=src python scripts/analyze_pingjiang_fire_rescue.py --data-root . --out outputs/fire_joint_screening_20261214_v1
python scripts/render_pingjiang_fire_screening.py --out outputs/fire_joint_screening_20261214_v1
python -m http.server 8789 --bind 127.0.0.1 --directory outputs/fire_joint_screening_20261214_v1
# 浏览器打开 http://127.0.0.1:8789/index.html
python -m pytest -p no:cacheprovider tests/test_fire_links.py tests/test_fire_morphology.py tests/test_rescue.py tests/test_rescue_search.py
```

筛查需要完整的全窗口火灾快照、v5/v3 路线表与几何线、源建筑数据及少量算法街块输入，这些均在本次 GitHub 归档中。日常展示使用自包含离线 HTML，不需要 Neo4j。若要重算更早实验，依相应报告和子包逐项恢复，不能把预期数据库状态当作实时状态。
