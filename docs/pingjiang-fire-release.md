# 平江火灾实验发布包 · 2026-12-09

代码分支为 `codex/pingjiang-fire-20261209`，版本标签为 `pingjiang-fire-20261209`。本包汇集已有实验、输入快照、审计和交互页面，采用公开仓库既有的 Release 附件方式分发数据。[GitHub Release](https://github.com/EMGit269/Neo4j/releases/tag/pingjiang-fire-20261209)

## 恢复和启动

建议在独立克隆中恢复。以下命令在项目根目录执行，安装环境需联网。数据下载使用仓库已有脚本，逐包检查大小和 SHA-256，解压时保留已有文件。

```bash
git clone --branch codex/pingjiang-fire-20261209 https://github.com/EMGit269/Neo4j.git
cd Neo4j
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev,plot,rescue]"
python scripts/download_research_data.py --manifest datasets/pingjiang-fire-20261209.json
python scripts/serve_pingjiang_fire_workspace.py --offline --port 8787
```

打开 <http://127.0.0.1:8787/>，可切换纯图、蔓延地图和组合路径。页面使用发布包中的日期快照，服务仅绑定本机。初次恢复可直接检查任意建筑和两站最短组合时间。360 栋的最后一段接驳仍待核验，界面分别显示到道路参考点的时间和缺口距离。

原 8777 小样本演示可单独启动。

```bash
python scripts/serve_pingjiang_fire_decay.py --offline --port 8777
```

## 包含的成果

| 附件 | 主要内容 |
| --- | --- |
| `pingjiang-fire-results-20261209.zip` | 1,406 栋全窗口、原 166 栋衰减演示、三页工作区、v5 组合路径、水面实验、Himoto 外部热作用结果 |
| `pingjiang-fire-inputs-20261209.zip` | 原 ID 建筑、道路、水域、OSM 设施来源、初始小样本和既有动作输入 |
| `pingjiang-fire-history-20261209.zip` | 早期轮次、形态和射线实验，1,260 栋旧窗口，路线 v1–v4 及完整中间结果 |
| `pingjiang-fire-codex-context-20261209.zip` | 整理后的 Codex 接续上下文、可直接粘贴的提示词、方法报告和任务书 |

ZIP 保持 `data/`、`outputs/`、`docs/` 的项目相对结构，每包内有文件指纹清单。下载清单另记录压缩包的 SHA-256。成果中的历史输入指纹对应原实验版本，发布时去除了派生文本里的本机目录。POI 源附件保留消防子集及其来源日期，去除了 XML 的 OSM 编辑者元数据，包内清单同时记录原文件与发布文件的指纹。

## 模型版本和适用范围

- 全窗口指数衰减图共有 1,406 栋、22,869 条有向几何边和 2,812 组起火点与材料组合。木结构、砖混的有效发射比例和受热阈值属于假设。图中分钟刻度沿用木棚试验衰减曲线的约 1.8 分钟换算，平江点燃时间仍待校准。[衰减模型](pingjiang-fire-source-decay.md) · [扩展范围](pingjiang-fire-expanded-window.md)
- 两个起点为因果巷消防救援站和用户补充的 X0829。v5 有 1,046 栋完整模型路径、360 栋待核接驳的道路参考路径。净宽、速度、换乘及跑步条件使用配置假设，数据叠压处保留来源路网并标记复核项。[组合路径](pingjiang-fire-combined.md)
- Himoto 与 Tanaka（2008）部分计算给定 T147 起火房间瞬时状态下的窗口辐射、窗外火焰辐射、风致羽流温升和条件飞火落点概率。假设源窗存在，接收立面按真实轮廓和模型高度划分。室内守恒方程、材料热解、墙体传热及连续引燃尚待接入。[复算说明](pingjiang-fire-himoto-experiment.md) · [论文 DOI](https://doi.org/10.1016/j.firesaf.2007.12.008)
- 水面的光学吸收与一次镜面反射在独立实验中计算，可查看吸收率、反射边和对照结果。[水面实验](pingjiang-fire-water.md)

## 重新计算

完整恢复四个 ZIP 后，以下入口可以重算对应实验。运算会写入各入口约定的输出目录，在独立克隆中操作。Neo4j 导入需另行配置本地连接及已有城市原图，相关 Cypher 和历史回读记录随包提供。

```bash
python -m pytest tests/test_fire_links.py tests/test_fire_morphology.py tests/test_rescue.py
ruff check src tests scripts
ruff format --check src tests scripts

# 1,406 栋全窗口的几何与衰减计算
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python scripts/run_pingjiang_fire_expanded.py --full-frame

# 两个消防站的车辆或摩托加跑步，沿用来源道路叠压处理
python scripts/run_pingjiang_fire_combined.py --osm-overlap
python scripts/render_pingjiang_fire_travel.py --osm-overlap

# 论文外部作用子模型，可将新结果输出到独立目录
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python scripts/run_pingjiang_fire_himoto.py --out outputs/fire_himoto_recomputed
```

已导出的图节点、关系、路线和日期回读足以查看已存情景。本发布操作的数据库状态以历史回读文件为准。全部建筑的真实材料、门窗、室内分隔、院墙、通行许可、供水能力和设施值守仍需调查。

## 来源和接续

OSM 数据署名为 © OpenStreetMap contributors，采用 ODbL-1.0。水光学常数来自 refractiveindex.info 的 CC0 数据表及 Hale 与 Querry（1973）。Rhino 数据的来源年份、模型高度和实际建筑对应继续沿用原项目的待核标记。[既有数据说明](../datasets/README.md) · [水常数数据表](../datasets/references/water-nk-hale-querry-1973.yml)

接续工作先读 `docs/pingjiang-fire-codex-context.md`。发布代码按仓库 Ruff 规则整理，数值输入和假设保留日期版本。整理后的上下文包含任务决策、入口、限制和下一步研究内容。

## 本次发布验证

在空目录恢复四个包后，三页工作区重建成功，页面、CSV 和只读接口共 10 项返回 200，8 组离线起火点查询通过，页面 JavaScript 语法检查通过。Himoto 全窗口重算的 1,405 条逐栋记录、18,914 条立面记录和 10 条加密积分复核记录与已保存数值逐项相同。代码测试为 101 项通过、1 项在线 Neo4j 集成测试跳过，Ruff 检查及格式检查通过。页面视觉交互仍以已有成果为基础，本次验证覆盖构建、数据与接口。[验证记录](../datasets/pingjiang-fire-validation-20261209.json)
