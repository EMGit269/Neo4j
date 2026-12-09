# 新 Codex 对话可用提示词

请接续这个仓库的平江火灾与消防救援研究。代码分支为 `codex/pingjiang-fire-20261209`，数据和成果在 GitHub Release `pingjiang-fire-20261209`。

先完整阅读 `docs/pingjiang-fire-codex-context.md`、`docs/pingjiang-fire-release.md` 和 `docs/pingjiang-fire-himoto-experiment.md`。检查工作目录的实际指令、Git 状态和已恢复的数据。通过 `scripts/download_research_data.py --manifest datasets/pingjiang-fire-20261209.json` 可取得并校验四个包。在项目环境内以 `scripts/serve_pingjiang_fire_workspace.py --offline --port 8787` 启动三页演示。

原建筑 ID、道路和自定义米制 CRS 必须保留。真实材料、门窗、院墙、耐火、许可和设施状态中未核实的字段保持假设或未知。现有衰减模型有分钟显示，但当地引燃时间待校准。最新 Himoto 实验已经复算外部作用子模型，完整的室内动态和连续引燃仍需接入。按我接下来提出的任务工作，保存可复现配置、实际结果、限制和验证记录。
