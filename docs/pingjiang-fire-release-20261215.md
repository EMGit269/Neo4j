# 平江片区火灾与救援成果归档 · 2026-12-15

本归档承接 [2026-12-09 基础发布](pingjiang-fire-release.md)，新增 12 月 14 日完成的火灾严重性与救援不便性联合分析、交互地图、汇报图、踏勘清单及 Codex 接续上下文。

## 下载与恢复

在项目分支 `codex/pingjiang-fire-20261215` 中，`datasets/pingjiang-fire-20261215.json` 列出六个 ZIP 分卷的大小和 SHA-256。可用仓库脚本将所有分卷下载、校验并恢复至项目根目录。既有文件会保留，完整恢复建议使用干净克隆。

```bash
git clone --branch codex/pingjiang-fire-20261215 https://github.com/EMGit269/Neo4j.git
cd Neo4j
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev,plot,rescue]"
python scripts/download_research_data.py --manifest datasets/pingjiang-fire-20261215.json
```

也可以从 [GitHub Release](https://github.com/EMGit269/Neo4j/releases/tag/pingjiang-fire-20261215) 手动下载分卷和 `SHA256SUMS-20261215.txt`。将六卷解压到同一个项目根目录。ZIP 内直接保留 `docs/`、`data/`、`outputs/` 等相对路径。

手动恢复时只需下载六个 `Pingjiang-*.zip` 分卷和校验文件，GitHub 自动生成的 Source code 压缩包仅含 Git 跟踪的文件。在空目录中运行以下命令。

```bash
shasum -a 256 -c SHA256SUMS-20261215.txt
for archive in Pingjiang-*-20261215.zip; do unzip -n "$archive"; done
```

仓库与 Release 另附 `pingjiang-fire-20261215.json`，其中记录了全部六个分卷的指纹。为避免循环校验，首卷内不重复放入这份下载清单。

## 分卷内容

| 文件 | 内容 |
|---|---|
| `Pingjiang-01-code-context-20261215.zip` | 代码、测试、配置、专题报告、历次方法文档与脱敏后的 Codex 研究问答、交接说明 |
| `Pingjiang-02-fire-models-20261215.zip` | 射线及形态研究、全窗口指数衰减、Himoto 外部热作用和水面光学结果 |
| `Pingjiang-03-fire-rescue-screening-20261215.zip` | 两站路线 v1–v5、统一工作区和 12 月 14 日联合筛选地图、图表、逐栋数据 |
| `Pingjiang-04-prestudy-dynamic-renewal-20261215.zip` | 166 栋救援预实验、S0–S3、瓶颈和改造候选、四种动态规划演示与历史更新研究 |
| `Pingjiang-05-city-data-geometry-roads-20261215.zip` | 建筑、道路、水域、POI、街块关系及城市图数据库导出 |
| `Pingjiang-06-publications-and-figures-20261215.zip` | 研究文献图、汇报 PDF、已有书面成果和预检记录 |

六卷都沿用项目相对路径，合并解压至同一个空目录后即可作为完整项目使用。下载脚本会将文件直接恢复到目标根目录。全包解压后约 1.3 GB，文件级校验见首卷 `datasets/archive-files.json`。

## 优先查看

无需解压全套数据即可下载[离线交互地图](https://github.com/EMGit269/Neo4j/releases/download/pingjiang-fire-20261215/index.html)、[汇报图 PDF](https://github.com/EMGit269/Neo4j/releases/download/pingjiang-fire-20261215/screening.pdf)、[踏勘清单](https://github.com/EMGit269/Neo4j/releases/download/pingjiang-fire-20261215/inspection.csv)和[全部建筑数据](https://github.com/EMGit269/Neo4j/releases/download/pingjiang-fire-20261215/buildings.csv)。地图下载后用浏览器打开。

- 联合分析说明在 [pingjiang-fire-rescue-screening.md](pingjiang-fire-rescue-screening.md)。
- 交互地图为 `outputs/fire_joint_screening_20261214_v1/index.html`。单独打开即可操作，无需 Neo4j。
- 中文踏勘清单为 `outputs/fire_joint_screening_20261214_v1/inspection.csv`。
- Codex 最新接续说明在 [pingjiang-fire-context-handoff-20261215.md](pingjiang-fire-context-handoff-20261215.md)。按日期整理的对话摘录在 [pingjiang-fire-codex-conversation-20261215.md](pingjiang-fire-codex-conversation-20261215.md)。
- 原方法和首轮预实验入口见 [pingjiang-fire-codex-context.md](pingjiang-fire-codex-context.md) 与 [pingjiang-rescue-preexperiment-plan.md](pingjiang-rescue-preexperiment-plan.md)。

## 12 月 14 日分析结果

全窗口 1,406 栋建筑，采用 22,869 条潜在有向辐射边、2,812 个起火点×材料组合以及 1,046 个有到楼时间的对象。两个材料情景在 5 个模型分钟内的波及数均达到各自第 80 百分位、且到达时间也达到其第 80 百分位的有 47 栋。另有 77 栋波及较多但最后接驳条件待核，未给这些楼编造到楼时间。

进一步在 3、5、8 个模型分钟、并切换两版道路连通假设后仍满足条件的有 6 栋。把第 90 百分位的更严门槛固定在 5 个模型分钟，两套路网下都过线的有 4 栋。其中 X0497 与 X0659 也在上述 6 栋之内。两栋共用一个模拟下车点，适合作为现场核路优先对象。

这些数量是候选排序结果，不是实测事故概率或法规危险等级。全砖混和全木结构为统一材料假设。模型分钟、入口、门窗、院墙、停车、许可、道路净宽及消防部署条件仍待实测。360 栋末段接驳保留为待核状态。

## 复现

查看纯图结构、蔓延模拟和最短路径三页演示，可在数据恢复后运行 `python scripts/serve_pingjiang_fire_workspace.py --offline --port 8787`，再打开 <http://127.0.0.1:8787/>。

恢复六卷并安装项目依赖后，从项目根目录运行。

```bash
PYTHONPATH=src python scripts/analyze_pingjiang_fire_rescue.py --data-root . --out outputs/fire_joint_screening_20261214_v1
python scripts/render_pingjiang_fire_screening.py --out outputs/fire_joint_screening_20261214_v1
python -m http.server 8789 --bind 127.0.0.1 --directory outputs/fire_joint_screening_20261214_v1
```

离线复算读取日期化图谱和路线导出，不连接或修改 Neo4j。完整输入 SHA-256 写在生成的 `audit.json`。相关测试为 32 项通过。GitHub Release 为完整归档入口，原有 12 月 9 日 Release 保留作基础版本。

历史文献图件保留来源与图号，引用及再使用请遵守原作者与出版方的许可。原始 Rhino 工程和来源 GIS 文件沿用[城市数据 Release](https://github.com/EMGit269/Neo4j/releases/tag/suzhou-data-20261125)。

OSM 数据署名 © OpenStreetMap contributors，采用 ODbL-1.0。消防 POI 来源 XML 仅保留五个设施对象并移除贡献者编辑者元数据。归档不包含 `.env`、Neo4j 本机连接配置或凭证。
