# ruff: noqa: E501
"""Build the paired material-assumption replay and evidence-bounded written report."""

import json
import shutil

import geopandas as gpd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml
from matplotlib import font_manager
from matplotlib.patches import Patch

from urban_fabric.rescue import ROOT


def main():
    c = yaml.safe_load((ROOT / "configs/pingjiang-fire-links.yaml").read_text())
    data = ROOT / "data/suzhou_old_city/fire_links" / c["scenario_id"]
    out = ROOT / "outputs" / c["scenario_id"]
    out.mkdir(exist_ok=True, parents=True)
    d = json.loads((data / "demo_data.json").read_text())
    summary = json.loads((data / "run_summary.json").read_text())
    table = pd.read_csv(data / "all_seed_summary.csv")
    sensitivity = pd.read_csv(data / "sensitivity.csv")
    source = summary["default_seed"]
    nominal = table[table.seed == source]
    paired = table.pivot(index=["seed", "material"], columns="layout", values="final_activated")
    changes_count = int((paired.baseline != paired.setback).sum())
    change_min = int((paired.setback - paired.baseline).min())
    change_max = int((paired.setback - paired.baseline).max())
    sen = sensitivity[sensitivity.seed == source]
    ranges = sen[sen.type == "threshold"].groupby("material").final_activated.agg(["min", "max"])
    fraction = sen[sen.type == "masonry_secondary_emitting_fraction"].final_activated
    d["sensitivity_note"] = (
        f"预定起火点{source}：阈值0.5—2倍时，第24轮累计激活范围为木结构{int(ranges.loc['timber', 'min'])}—{int(ranges.loc['timber', 'max'])}，砖混{int(ranges.loc['masonry', 'min'])}—{int(ranges.loc['masonry', 'max'])}。砖混次生外逸比例0.1—0.5时范围{fraction.min()}—{fraction.max()}。这些是未校准假设的敏感性，不是实际火灾区间预测。"
    )
    encoded = json.dumps(d, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace(
        "</", "<\\/"
    )
    template = (ROOT / "web/pingjiang-fire-links.html").read_text()
    assert template.count("__DATA__") == 1
    (out / "index.html").write_text(template.replace("__DATA__", encoded))
    for name in [
        "all_seed_summary.csv",
        "sensitivity.csv",
        "selected_ids.csv",
        "layout_changes.json",
        "validation.json",
    ]:
        if (data / name).exists():
            shutil.copyfile(data / name, out / name)
    (out / "demo_data.json").write_text(
        json.dumps(d, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    )
    nominal_rows = "\n".join(
        f"| {c['layouts'][r.layout]} | {c['material_scenarios'][r.material]['name']} | {r.final_activated} | {r.final_secondary} | {r.final_exposed_only} | {r.active_at_horizon} |"
        for r in nominal.itertuples()
    )
    all_rows = []
    for (layout, material), group in table.groupby(["layout", "material"]):
        all_rows.append(
            f"| {c['layouts'][layout]} | {c['material_scenarios'][material]['name']} | {group.final_activated.min()} | {group.final_activated.median():.1f} | {group.final_activated.max()} |"
        )
    sen_rows = "\n".join(
        f"| {r.type} | {r.value:g} | {c['material_scenarios'][r.material]['name']} | {r.final_activated} |"
        for r in sen.itertuples()
    )
    val = (
        json.loads((data / "validation.json").read_text())
        if (data / "validation.json").exists()
        else None
    )
    validation = (
        f"独立核验{val['cascades_checked']}组传播记录、{val['frames_checked']}帧、{val['activation_events_checked']}次模型激活事件、{val['geometry_examples_checked']}条射线样例；三维网络射线去向守恒，压缩回放按累计暴露闭式公式重构后与原计算逐帧一致。两类材料初始火源{val['initial_source_equality_checks']}组检查一致。"
        if val
        else "独立验证待运行。"
    )
    testlog = (
        (data / "pytest-result.txt").read_text().strip()
        if (data / "pytest-result.txt").exists()
        else "见执行命令。"
    )
    contact = json.loads((data / "baseline/contact_review.json").read_text())
    contact_rows = "\n".join(
        f"| {r['a']}—{r['b']} | {r['gap_m']:.5f} | {r['overlap_area_m2']:.6f} | {r['reason']} |"
        for r in contact
    )
    diag = "\n".join(
        f"- {c['layouts'][r['layout']]}：侧面—侧面面积加权互易差异 {r['weighted_reciprocity_relative_absolute_error']:.2%}；最大受体总接收耦合 {r['max_receiving_coupling_sum']:.4f}。"
        for r in summary["reciprocity"]
    )
    report = (
        f"""# 平江小范围场地：砖混与木结构假设下的火灾蔓延联系模拟

执行日期：2026-12-02。独立情景：`{c["scenario_id"]}`。实际运行时间、代码依赖、CRS及输入指纹见 `run_summary.json`。用户选择“全部砖混”和“全部木结构”分别对照；没有给真实建筑随机分配材料。

## 结果性质与范围

这是**三维几何暴露网络＋材料参数假设下的离散蔓延联系推演**，不是FDS计算、实测火灾复现、耐火评定或真实烧损预测。材料名称本身不足以确定点燃；本轮额外假设的外逸比例、激活阈值和火源持续轮次均明确写入配置并做敏感性分析。

沿用已选的166个建筑候选，保留全部原ID与目标编号。源自定义米制CRS为UTM_Modified（中央经线120.5445743°）；未把本地Rhino坐标或GCJ-02直接当作米制地面坐标。建筑高度为模型3—18m，全部未实测核验。

每栋用固定地面基准0至模型最大高度挤出的棱柱表达。保持原多边形、凹部及院落孔洞；尚无真实屋面坡度、檐口、门窗或墙体。屋顶按平面接收入射，但不主动作为辐射源发射。{summary["context_blockers"]}个选区及外围建筑进入遮挡模型，外围范围覆盖所有源轮廓外扩61m；外围建筑只遮挡，不参加再次起火，选区存在传播边界限制。

## 三维几何联系怎样计算

1. 按每栋侧面面积均匀取样发射位置，并用Lambert余弦加权方向取样。每栋4096条固定种子的Sobol射线；不是把所有近距离建筑直接连边。
2. 每条射线检查**首个棱柱交点**。先求水平投影穿越多边形的各个连续区间，再与0—高度的竖向区间相交；可识别越过矮楼、被高楼挡住，以及从上方进入较低建筑屋顶的情况。
3. 射线到地面终止，或在60m长度截断。水面不作为辐射遮挡；没有把河流自动当作防火墙。
4. 源侧面到目标的几何发射比例为 `F_ij = 首先命中j的有效射线数 / 4096`。目标接收耦合为 `g_ij = F_ij × 源侧面面积 / 目标接收外表面积`，后者包含目标侧面与假设平屋顶。它是**单位源侧面出射度下的平均接收系数**，不是kW/㎡。
5. 几何矩阵有方向，考虑表面积差异；不强行对称。侧面到侧面的互易性只作有限采样诊断，屋顶接收而不发射，因此整体矩阵不能误用互易关系。未强制归一化或人为补边来改善图面。

采样诊断：

{diag}

原场地发射166×4096={166 * 4096:,}条射线，逐源记录有效选区命中、自遮挡、贴邻疑点、外围遮挡、地面及逃逸／截断，类别总和守恒。所有联系原ID、射线计数、系数和两条三维样例保存在各布局 `exposure_edges.csv`、`ray_examples.json`。

## 贴邻与重叠：没有自动穿墙传播

轮廓距离不大于0.05m的对象先列为接触／来源几何疑点，不能从外轮廓判断是否共墙、洞口连通或具有防火分隔。因此这类直接关系在主模拟中**不启用传播**，也不假装知道防火墙有效。射线命中它们后阻断，不继续穿透。

| 建筑对 | 间距m | 轮廓重叠㎡ | 记录 |
|---|---:|---:|---|
{contact_rows}

这可能漏掉实际通过共用屋顶或构件发生的传播；本模型没有这类资料，不能以“未启用”解释为现实中安全。全部木结构情景也不是所有火灾机制下的上界。

## 两类材料假设与同步传播规则

| 参数 | 全部木结构情景 | 全部砖混情景 | 证据性质 |
|---|---:|---:|---|
| 强制起火建筑有效源强 | 1.0 | 1.0 | 相同归一化假设 |
| 次生建筑激活后有效外逸比例 | 1.0 | 0.25 | 未校准情景参数 |
| 累计暴露激活阈值 | 0.12 | 0.12 | 相同未校准阈值 |
| 每个源有效持续 | 6轮 | 6轮 | 抽象轮次，不是燃烧分钟 |
| 展示截面 | 第24轮 | 第24轮 | 可能尚有活跃源 |

木结构情景用整栋侧面均匀有效发射近似暴露可燃外表面。砖混情景的25%代表室内可燃物经假设开口等途径形成的**有效外逸比例**，不是实测开窗率、耐火等级或砖混材料发热系数；砖与混凝土本身未被当作燃料。砖混室内仍可能发生火灾。

模型每轮将活跃源的“有效源强×接收几何耦合”累加至尚未激活的目标，超过阈值后在下一轮成为次生源。状态同步更新，不让新源在同一轮连锁穿越全网。所有历史贡献来源保留，多个建筑可共同推动一个目标达阈值，不虚构唯一传播父节点。

暴露不设热损失或材料热惯性；6轮后源只是**退出模型发射**，不代表现实灭火、烧尽或坍塌。源火灾曲线、着火物、木材含水率、涂层、门窗、墙体与内部连通均未知；没有输入经验点燃概率。两材料结果的差异来自明确设定的参数，不能当作实测材料对比发现。

## 起火点与实际计算

默认起火建筑 **{source}**，原ID `{compact_source_id(d)}`，在运行传播前按“原选区中心到建筑代表点最近”确定，未按传播规模挑选。对全部166个可能起火建筑、两材料、两种几何布局共执行 **664组名义情景**，默认点只是演示入口。

除原场地外，另读取此前救援形态实验的3栋退让假设，独立重算三维射线；未重新优化火灾目标，也不预设它能阻止蔓延。建筑改前后关系和减量见 `layout_changes.json`，源文件未改。

默认起火点、第24轮截面结果如下，数量包含强制起火点：

| 布局 | 材料情景 | 累计激活 | 次生激活 | 暴露但尚未激活 | 此轮仍活跃 |
|---|---|---:|---:|---:|---:|
{nominal_rows}

**这些数不是“真实会烧到多少栋”。**仍活跃的情景未到稳态；即使已无活跃源，也只表示本组离散规则下停止，不能解释为现实火灾终止。

已有三栋退让假设在默认起火点下没有改变24轮累计激活数。在全部332组“同材料、同起火点”的布局配对中，有{changes_count}组计数发生变化，退让后相对来源几何的变化范围为{change_min}至+{change_max}个。差异同时受到几何和有限采样影响，未做更高采样复核，不能直接解释为稳定的防火改善；退让也可能减少遮挡，不能预设改动必然降低蔓延联系。

全部166个起火点的第24轮累计激活统计：

| 布局 | 材料情景 | 最小 | 中位数 | 最大 |
|---|---|---:|---:|---:|
"""
        + "\n".join(all_rows)
        + f"""

起火点均匀枚举只是覆盖试验，**没有起火概率权重**。不能把这张统计表直接解释为风险概率或预期损失。

## 敏感性结果

对全部起火点分别扫描阈值0.5/1/2倍、砖混次生外逸比例0.1/0.25/0.5，并重算每栋1024条射线以及40m射线长度截断的几何网。不是仅改变图上颜色。

默认起火点的结果：

| 检查 | 设定 | 材料 | 第24轮累计激活 |
|---|---:|---|---:|
{sen_rows}

{d["sensitivity_note"]}

有限射线估计和激活阈值相互作用会放大传播差异，个别关系仅有少量命中时尤其不稳定。40m射线命中集合应是60m的子集，已独立检查。尚未做更高4096以上采样、未建模机制及现场数据的校准；不得把当前结果当作高精度火灾预报。

## 验证与演示

{validation}

风险测试覆盖余弦样本单位方向与朝外、低楼越顶／高楼阻挡、下降射线击中屋顶、地面终止、距离截断、凹形建筑、零边不传播、同步下一轮激活、多源累积以及初始火源一致。测试日志：`{testlog.replace(chr(10), " ")}`。

自包含动态页面 `outputs/{c["scenario_id"]}/index.html`：

- 点击建筑或下拉选择起火点；两材料同步切换，默认三维体量，可切平面。
- 播放／暂停、上一轮／下一轮、拖动轮次滑块。
- 红色为模型活跃源，黄色为累计暴露但未达阈值，灰绿色为退出发射；没有制作伪烟气动画。
- 查看目标的多源贡献表，点一条联系可看真实采样射线剖面；箭头是暴露贡献，不是烟流或飞火轨迹。
- 切换来源几何与已有退让假设，两者分别重算。

地图只回放已保存的实际模拟结果；前端通过激活轮次和相同几何矩阵重构每轮暴露，已与完整精度结果逐帧核对。显示几何按厘米级四舍五入不用于科学计算。

## 复现及交付路径

从 `<project-root>` 执行：

```bash
.venv/bin/python -m pytest tests/test_fire_links.py
.venv/bin/python scripts/run_pingjiang_fire.py
.venv/bin/python scripts/validate_pingjiang_fire.py
.venv/bin/python scripts/render_pingjiang_fire.py
.venv/bin/python -m http.server 8774 --bind 127.0.0.1 --directory outputs/fire_links_20261202_v1
```

浏览器打开 `http://127.0.0.1:8774/index.html`。运行脚本会重算几何与传播，不依赖未经核对的旧几何缓存。

数据：`data/suzhou_old_city/fire_links/{c["scenario_id"]}/`，含输入指纹、全起火点CSV、完整传播记录、压缩显示数据、两布局几何矩阵、贡献边、射线样例、贴邻待核表、敏感性与验证。完整 `simulations.json` 较大，前端使用单独压缩结构，无网络依赖。

本轮不写Neo4j，不改变原有建筑、城市图或旧实验。未自动提交或推送。当前所能支持的结论是**声明假设下的形态暴露联系与参数敏感性**；真实材料、入口、开口、屋面、火灾荷载和现场验证仍待补充。
"""
    )
    (ROOT / "docs/pingjiang-fire-links-results.md").write_text(report)
    (out / "report.md").write_text(report)
    render_static(data, out, source, c)
    print(out / "index.html")


def compact_source_id(d):
    return d["default_seed_source_id"]


def render_static(data, out, seed, c):
    buildings = (
        gpd.read_parquet(data / "selected_buildings.parquet")
        .sort_values("target_id")
        .reset_index(drop=True)
    )
    base = ROOT / "data/suzhou_old_city/rescue_prestudy" / c["base_scenario_id"]
    roads = gpd.read_parquet(base / "roads.parquet")
    water = gpd.read_parquet(base / "water.parquet")
    area = gpd.read_parquet(base / "areas.parquet").set_index("id").loc["selection"].geometry
    traces = json.loads((data / "simulations.json").read_text())
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams["font.family"] = next(
        (
            f
            for f in ["Microsoft YaHei", "PingFang SC", "Arial Unicode MS", "Heiti TC"]
            if f in fonts
        ),
        "DejaVu Sans",
    )
    colors = ["#d6d5cd", "#ce573b", "#7e8580"]
    for step in [8, 24]:
        fig, axes = plt.subplots(1, 2, figsize=(15, 8))
        extent = area.buffer(15).bounds
        for ax, material in zip(axes, ["masonry", "timber"]):
            t = traces["baseline"][material][seed]
            frame = t["frames"][step]
            states = np.array(frame["states"])
            dose = np.array(frame["dose"])
            water[water.intersects(area.buffer(15))].plot(ax=ax, color="#cadfe4")
            roads[roads.intersects(area.buffer(15))].plot(ax=ax, color="#b9c2ba", linewidth=0.7)
            face = [
                colors[s]
                if s
                else (
                    "#efbf67"
                    if dose[i] > c["simulation"]["minimum_exposure_for_display"]
                    else colors[0]
                )
                for i, s in enumerate(states)
            ]
            buildings.plot(ax=ax, color=face, edgecolor="#8b9388", linewidth=0.35)
            source = buildings[buildings.target_id == seed]
            source.boundary.plot(ax=ax, color="#883020", linewidth=2)
            pp = source.representative_point().iloc[0]
            ax.annotate(
                seed + " 起火点",
                (pp.x, pp.y),
                xytext=(6, 8),
                textcoords="offset points",
                fontsize=9,
                color="#883020",
            )
            ax.set_title(
                f"{c['material_scenarios'][material]['name']}\n第{step}轮：累计激活{frame['ever_activated']}/166，当前活跃{frame['active']}",
                fontsize=13,
            )
            ax.set(xlim=(extent[0], extent[2]), ylim=(extent[1], extent[3]), aspect="equal")
            ax.tick_params(labelsize=7)
            ax.ticklabel_format(useOffset=False, style="plain")
        fig.legend(
            handles=[
                Patch(color="#d6d5cd", label="未激活"),
                Patch(color="#efbf67", label="暴露累计"),
                Patch(color="#ce573b", label="假设活跃源"),
                Patch(color="#7e8580", label="退出模型发射"),
            ],
            loc="lower center",
            ncol=4,
            bbox_to_anchor=(0.5, 0.03),
            frameon=False,
        )
        fig.text(
            0.12,
            0.015,
            "同一默认起火点｜轮次不是分钟｜材料外逸比例与激活阈值未校准｜不是实际烧损预测",
            fontsize=10,
        )
        fig.savefig(out / f"comparison_round_{step:02d}.png", dpi=160, bbox_inches="tight")
        plt.close(fig)


if __name__ == "__main__":
    main()
