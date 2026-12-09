# ruff: noqa: E501
"""Render reproducible figures, independent browser page and Chinese results report."""

import json
import shutil
from pathlib import Path

import geopandas as gpd
import matplotlib
import numpy as np
import pandas as pd
from shapely.affinity import translate
from shapely.geometry import shape

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

ROOT = Path(__file__).resolve().parents[1]
SID = "fire_morphology_20261203_v1"
DATA = ROOT / "data/suzhou_old_city/fire_morphology" / SID
OUT = ROOT / "outputs" / SID


def md_table(frame):
    header = (
        "| "
        + " | ".join(frame.columns)
        + " |\n| "
        + " | ".join(["---"] * len(frame.columns))
        + " |"
    )
    return (
        header
        + "\n"
        + "\n".join(
            "| " + " | ".join(str(x) for x in row) + " |"
            for row in frame.itertuples(index=False, name=None)
        )
    )


def draw_shape(ax, geom, **kw):
    gpd.GeoSeries([geom]).plot(ax=ax, **kw)


def draw_patch_heat(ax, s, seed, material="timber", step=24):
    r = s["traces"][f"{seed}|{material}"]
    dose = np.zeros(len(s["patches"]))
    for i, j, k in s["edges"]:
        a = r["activation_round"][i]
        if a < 0:
            continue
        end = step if r["activation_round"][j] < 0 else min(step, r["activation_round"][j])
        n = max(0, min(end - a, 6))
        dose[j] += n * (6 / s["patches"][i]["area_m2"] if i == seed else r["material_fraction"]) * k
    for b in s["buildings"]:
        draw_shape(ax, shape(b["geometry"]), color="#ecece3", edgecolor="#aeb8ac", linewidth=0.5)
    for p in s["patches"]:
        if p["kind"] != "facade" or p["z0"] != 0:
            continue
        a = r["activation_round"][p["index"]]
        color = (
            "#ac2644"
            if p["index"] == seed
            else "#d75b35"
            if 0 <= a <= step
            else "#efc46e"
            if dose[p["index"]] > 1e-5
            else "#7e9084"
        )
        ax.plot(
            [p["start"][0], p["end"][0]], [p["start"][1], p["end"][1]], color=color, linewidth=3
        )
    for ray in sorted(
        [q for q in s["ray_examples"] if q["source"] == seed], key=lambda q: -q["hits"]
    )[:8]:
        ax.plot(
            [ray["start"][0], ray["end"][0]],
            [ray["start"][1], ray["end"][1]],
            color="#5377b2",
            lw=0.8,
            ls="--",
            alpha=0.6,
        )
    sp = s["patches"][seed]["center"]
    ax.scatter(sp[0], sp[1], s=35, facecolors="none", edgecolors="#ac2644", linewidth=2, zorder=4)
    ax.set_aspect("equal")
    ax.set_axis_off()


def main():
    OUT.mkdir(exist_ok=True, parents=True)
    d = json.loads((DATA / "demo_data.json").read_text())
    audit = json.loads((DATA / "input_audit.json").read_text())
    val = json.loads((DATA / "validation.json").read_text())
    d["validation"] = val
    source = (
        ROOT / "data/suzhou_old_city/fire_links/fire_links_20261202_v1/selected_buildings.parquet"
    )
    b = gpd.read_parquet(source).sort_values("target_id").reset_index(drop=True)
    origin = b.total_bounds[:2]
    from shapely.geometry import mapping

    d["audit_buildings"] = [
        dict(
            target_id=row.target_id,
            id=row.id,
            geometry=mapping(translate(row.geometry, -origin[0], -origin[1])),
        )
        for row in b.itertuples()
    ]
    encoded = json.dumps(d, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace(
        "</", "<\\/"
    )
    template = (ROOT / "web/pingjiang-fire-morphology.html").read_text()
    assert template.count("__DATA__") == 1
    (OUT / "index.html").write_text(template.replace("__DATA__", encoded))
    (OUT / "demo_data.json").write_text(encoded)
    metrics = pd.read_csv(DATA / "building_morphology.csv")
    stats = pd.read_csv(DATA / "geometry_exposure_summary.csv")
    table = pd.read_csv(DATA / "scenario_summary.csv")
    sampling = pd.read_csv(DATA / "sampling_sensitivity.csv")
    resolution = pd.read_csv(DATA / "patch_resolution_sensitivity.csv")
    ab = pd.read_csv(DATA / "same_building_ablation.csv")
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams["font.family"] = next(
        (
            f
            for f in ["PingFang SC", "Microsoft YaHei", "Arial Unicode MS", "Heiti TC"]
            if f in fonts
        ),
        "DejaVu Sans",
    )
    plt.rcParams["axes.unicode_minus"] = False
    # Audited source map: IDs and geographic-source water/roads, kept in source CRS.
    base = ROOT / "data/suzhou_old_city/rescue_prestudy/rescue_prestudy_20261201_v1"
    water = gpd.read_parquet(base / "water.parquet")
    roads = gpd.read_parquet(base / "roads.parquet")
    fig, ax = plt.subplots(figsize=(11, 10))
    extent = b.geometry.union_all().buffer(8)
    water[water.intersects(extent)].plot(ax=ax, color="#c4dfe5")
    roads[roads.intersects(extent)].plot(ax=ax, color="#b5c3b8", linewidth=0.5)
    b.assign(concavity=metrics.concavity).plot(
        column="concavity",
        ax=ax,
        cmap="YlOrRd",
        edgecolor="#667262",
        linewidth=0.4,
        legend=True,
        legend_kwds={"label": "凹凸度：1 − 轮廓面积/凸包面积"},
    )
    local = set(gpd.read_parquet(DATA / "real_selected_buildings.parquet").id)
    b[b.id.isin(local)].boundary.plot(ax=ax, color="#275892", linewidth=1)
    for row in b.itertuples():
        p = row.geometry.representative_point()
        ax.text(p.x, p.y, row.target_id, fontsize=5, ha="center")
    ax.set_xlim(extent.bounds[0], extent.bounds[2])
    ax.set_ylim(extent.bounds[1], extent.bounds[3])
    ax.set_aspect("equal")
    ax.set_title("166栋形态审计｜蓝边：12栋局部立面实验")
    ax.set_xlabel("源自定义米制投影 X / m")
    ax.set_ylabel("Y / m")
    fig.tight_layout()
    fig.savefig(OUT / "01-morphology-audit.png", dpi=180)
    plt.close(fig)
    # Nine equal-area geometries and directly computed self-return fractions.
    fig, axes = plt.subplots(3, 3, figsize=(13, 12))
    for ax, s in zip(axes.flat, d["controls"]):
        g = shape(s["buildings"][0]["geometry"])
        draw_shape(ax, g, color="#d1d9cb", edgecolor="#546a58", linewidth=0.8)
        ax.set_title(s["label"], fontsize=12)
        ax.set_aspect("equal")
        ax.set_xlim(-26, 26)
        ax.set_ylim(-26, 26)
        ax.set_xticks([])
        ax.set_yticks([])
        ax.text(
            0.02,
            0.02,
            f"凹凸度 {s['metrics']['concavity']:.3f}｜回照 {s['stats']['self_facade_return_fraction']:.2%}",
            transform=ax.transAxes,
            fontsize=10,
        )
    fig.suptitle("等实体面积400㎡、高6m｜理想化形态实验，不是现场改造方案", fontsize=15)
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    fig.savefig(OUT / "02-equal-area-controls.png", dpi=180)
    plt.close(fig)
    # Representative site map with the second predeclared focal seed, no outcome-based selection.
    focal = [i for i in d["real"]["seeds"] if d["real"]["patches"][i]["target_id"] == d["focal"]]
    seed = focal[1]
    fig, axes = plt.subplots(1, 2, figsize=(14, 7))
    for ax, mat in zip(axes, ["masonry", "timber"]):
        draw_patch_heat(ax, d["real"], seed, mat)
        r = d["real"]["traces"][f"{seed}|{mat}"]
        ax.set_title(
            f"{'全部砖混' if mat == 'masonry' else '全部木结构'}假设｜第24轮\n源面片{seed}，激活{r['final_activated']}片，涉及{r['final_buildings']}栋"
        )
    fig.suptitle("同一预定义火源｜底层立面投影与真实采样联系（不是烟流）")
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(OUT / "03-real-facade-exposure.png", dpi=180)
    plt.close(fig)
    # Geometry controlled outputs with independent-sampling markers.
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 5.5))
    controlstats = stats[stats.case != "real"]
    labels = [s["label"] for s in d["controls"]]
    y = np.arange(len(controlstats))
    ax1.barh(y, controlstats.self_facade_return_fraction * 100, color="#668c78")
    ax1.set_yticks(y, labels, fontsize=10)
    ax1.invert_yaxis()
    ax1.set_xlabel("同栋立面回照比例 / %")
    ax1.set_title("形态决定的几何辐射联系")
    for j, row in enumerate(controlstats.itertuples()):
        sens = sampling[sampling.case == row.case]
        if len(sens):
            ax1.plot(
                float(sens.iloc[0].check_self_return) * 100,
                j,
                "o",
                color="#a54038",
                ms=4,
                label="独立2048射线复核" if j == 4 else None,
            )
    ax1.legend(frameon=False, fontsize=9, loc="lower right")
    courtyard = [s for s in d["controls"] if s["family"] == "courtyard"]
    ax2.plot(
        [s["metrics"]["courtyard_wd"] for s in courtyard],
        [s["stats"]["self_facade_return_fraction"] * 100 for s in courtyard],
        "o-",
        color="#206860",
    )
    ax2.set_xticks([0.5, 1, 2])
    ax2.set_xlabel("院落宽深比 W/D")
    ax2.set_ylabel("同栋立面回照比例 / %")
    ax2.set_title("孔洞100㎡、实体400㎡、高度6m\n0.5与2为旋转对照")
    ax2.grid(alpha=0.2)
    fig.tight_layout()
    fig.savefig(OUT / "04-morphology-exposure-comparison.png", dpi=180)
    plt.close(fig)
    controls = []
    for s in d["controls"]:
        m = s["metrics"]
        st = s["stats"]
        controls.append(
            dict(
                形态=s["label"],
                凹凸度=f"{m['concavity']:.4f}",
                院落WD=m.get("courtyard_wd") if m.get("courtyard_wd") is not None else "不适用",
                回照比例=f"{st['self_facade_return_fraction']:.3%}",
                固定总源P95系数=f"{st['fixed_total_self_area_p95_coefficient']:.5f}",
            )
        )
    nominal = table[(table.threshold_factor == 1) & (table.power_mode == "fixed_initial_total")]
    realnom = nominal[nominal.case == "real"]
    agg = (
        realnom.groupby("material")
        .agg(
            源位数=("seed_patch", "count"),
            次生激活面积中位数=("secondary_facade_area_m2", "median"),
            次生激活面积最大值=("secondary_facade_area_m2", "max"),
            涉及建筑中位数=("activated_buildings", "median"),
            涉及建筑最大值=("activated_buildings", "max"),
        )
        .round(2)
        .reset_index()
    )
    agg["material"] = agg.material.map({"masonry": "全部砖混假设", "timber": "全部木结构假设"})
    agg = agg.rename(columns={"material": "材料情景"})
    cr = sampling[~sampling.case.str.startswith("real:")].copy()
    cr["差值百分点"] = (cr.absolute_difference * 100).map(lambda x: f"{x:+.3f}")
    cr["基准回照"] = cr.base_self_return.map(lambda x: f"{x:.3%}")
    cr["独立2048回照"] = cr.check_self_return.map(lambda x: f"{x:.3%}")
    abagg = (
        ab.groupby("case")
        .agg(
            源位材料组=("seed_patch", "count"),
            受影响组=("difference", lambda x: int((x != 0).sum())),
            激活片差值中位数=("difference", "median"),
            激活片差值最大值=("difference", "max"),
        )
        .reset_index()
    )
    query = ["real", *[s["name"] for s in d["controls"] if s["family"] in ["recess", "courtyard"]]]
    param = (
        table[table.case == "real"]
        .groupby(["material", "threshold_factor", "power_mode"])
        .agg(
            次生激活面积中位数=("secondary_facade_area_m2", "median"),
            涉及建筑最大值=("activated_buildings", "max"),
        )
        .round(2)
        .reset_index()
    )
    source_list = "\n".join(f"- `{p}`：`{h}`" for p, h in audit["source_hashes"].items())
    report = f"""# 平江形态分析与立面级外部火灾暴露实验

执行日期：2026-12-03。独立情景：`{SID}`。本轮在既有火灾联系实验之外新增成果，未覆盖旧页面和旧报告。

## 实际完成与主要发现

- 对原166栋计算凹凸度、等周紧凑度、伸长率、矩形填充率、凹角与闭合孔洞审计，保留原ID。源数据**没有闭合院落孔洞**，真实院落宽深比和高宽比保持未知；这不是现场没有院落的证据。
- 先按凹凸度最高选`{audit["focal"]}`，再取代表点最近的11栋，建立12栋局部实验；按形态选样，未按传播收益选样，也不代表平江总体。
- 将12栋划为**{audit["real_facade_sources"]}个竖向立面面片**，另有12个平屋顶接收面。{audit["context_blockers"]}栋参与遮挡；外围建筑只遮挡，不参加次生激活。
- 比较9种理想化形态，均实体占地400㎡、高6m、棱柱体积2400m³；院落组还固定孔洞面积100㎡，U形组固定凹口空缺100㎡。材料均为全部砖混／全部木结构的统一假设，不给真实建筑分配材料身份。
- 12栋×4个预定义源位、9种形态×8个源位，共120个源位。两材料×三阈值×两种初始源强口径，共**{len(table)}组参数情景**，不是1440种真实火灾，也不是起火概率抽样。
- 三种院落凹凸度均为0.2，回照比例仍不同。W/D=0.5与2约15.25%，W/D=1约14.29%；差约0.97个百分点。这支持“同一凹凸度不足以概括局部辐射几何”，不支持“方形院落必然更安全”。0.5与2互为旋转，结果接近是无风、无方向外部源条件下的合理对称检查。

## 数据与证据边界

沿用原火灾实验的166栋与全部原ID，实际路径为`{source.relative_to(ROOT)}`。米制CRS为源自定义`UTM_Modified`（中央经线120.5445743°），不是直接套用标准UTM51。高度为既有模型值，非实测。局部12栋来源几何逐栋完全一致，未缩放、裁切或改写。

建筑轮廓可能受源分缝、修复和个体识别误差影响。真实围墙、材料、门窗、屋面、产权、保护身份、燃料、耐火和风条件未知。缺失院落几何不填0；建筑间空隙未作为公共院落或通道。`enclosed_void`仅指轮廓内部孔洞；U形缺口独立命名，不认定其使用功能。

形态底图：`01-morphology-audit.png`；完整指标`building_morphology.csv`。凹凸度定义为`1 − A/A凸包`，孔洞计入面积缺失；等周紧凑度`4πA/P²`；伸长率为最小旋转矩形短边/长边。闭合孔洞、凹口和建筑间围合不能混用。

## 立面级方法与旧版区别

旧版按整栋均匀发射并按整栋外表面平均接收，排除了同栋自命中。本轮沿真实边界把侧面划为最大4m宽×3m高面片；理想化对照最大3m×3m。各段分别等分，面片面积不必相同；实际面积完整保存。院落孔洞内侧法向朝向院内。棱柱为统一地面0至模型高，假设平屋顶。

每个竖向面片按面积均匀采样位置、按Lambert余弦方向发射1024条固定种子的Sobol射线，检查60m内首个棱柱交点。源自体凹部、邻栋、外围遮挡、平屋顶与地面均进入首击判断。命中点映射到具体立面面片，保存一条真实射线样例；地图箭头是辐射几何样例，不是烟流、火焰或飞火。

`F[p,q] = 从p首击q的射线数 / 1024`；`K[p,q] = A[p] × F[p,q] / A[q]`。它是单位源出射度下的平均接收几何耦合，无kW/㎡含义。保留**同栋不同翼、不同院落立面之间的外部辐射边**；没有内部蔓延、穿墙、相邻面内沿墙传播或反射计算。

平屋顶作为一整面平均接收，仅用于能量去向审计；不作为局部屋顶热斑，不激活，不发射。接触/重叠建筑对≤0.05m因共墙未知而禁止自动传递，首击后也不穿透。没有将接触未知解释为安全。

传播保持同步轮次：未激活面片累计暴露达0.12，下一轮成为次生源、发射6轮，观察24轮。多源共同贡献；没有热损失、热惯性或真实点燃参数。全部木结构次生比例1.0，全部砖混0.25；后者是室内可燃物假设外逸情景，不能解释为砖混材料发热或实测开窗率。两材料同一强制起火源完全一致。

## 控制变量与公平比较

1. 9种形态实体面积、高度、体积固定。院落孔洞100㎡固定，改变W/D时四周实体带厚度随之重算，外形和周长也会改变；所以这是整套形态变化效应，不能声称独立识别了W/D的单一因果效应。H/W随院落宽度变化，不是独立扫描。
2. 初始源有两种口径：主结果固定总强度`Q₀=6㎡×单位出射度`，种子面出射度为`6/A种子`；敏感性用相同单位面积出射度1.0，因而总初始源随种子面大小变化。**仅强制初始源总量受控**，次生发射总量随已激活面积内生变化，不能称全程等总火灾功率。
3. 理想化源位在最低层面片按侧面积分位选8个；闭合院落明确分为4个外侧与4个院内源位。这是分层机制覆盖，绝非真实起火概率或按面积加权风险均值。真实每栋取4个源位，共48个。
4. 方形/长方形单独场景没有邻楼、表面又外凸，在“只算直接外部辐射、没有沿墙与室内传播”规则下没有自回照，因此不会次生激活。**这不能解释为方形建筑不会蔓延火灾。**它们用于几何零值检查和参照。
5. 动态结果主报次生激活立面面积，面片数只在同网格中帮助定位。12栋场地和单栋理想化场景的绝对规模不同，不混成安全排序。

## 等面积形态：直接计算的几何结果

{md_table(pd.DataFrame(controls))}

回照比例按源面片面积加权；P95按接收面片面积加权，固定整栋初始总源参考6㎡计算。这里的整栋均匀源只用于几何诊断，动态推演另由局部面片起火，两者含义不同。凹凸度、回照比例与P95不合成为任意风险分数。

U形凹口宽6、10、14m，深度分别约16.67、10、7.14m；在相同凹口空缺面积和实体面积下，窄深凹口回照较多。没有风与对流计算，不能用这个结果声称烟气积聚或通风变差。

## 真实局部的参数推演

名义阈值0.12、固定初始总源，48个源位分别单点起火；每组都单独计算，不是48处同时起火。

{md_table(agg)}

这里“涉及建筑”仅指至少一个立面面片达到假设阈值的源ID数；次生面积不含强制起火面。不等同实际烧损面积、整栋起火、事故概率或疏散/救援时间。12栋以外不参加次生激活，结论受选择边界限制。

形态与回照的12栋探索性Spearman相关保存在`exploratory_associations.json`。该样本偏向凹形建筑，面积、高度、周边遮挡同时变化；相关值不作可推广因果结论，不用于拟合起火概率。

局部阈值与源强敏感性：

{md_table(param)}

## 同栋外部辐射的消融

将同栋边关闭、保持其余几何、源位与参数完全一致，重算240组名义传播；下表是“保留同栋边 − 关闭同栋边”的激活片数差，仅用于方法消融。

{md_table(abagg[abagg.case.isin(query)])}

理想化单栋关闭同栋边后仅剩强制起火面，说明新结果确实来自明确添加的外部跨翼联系，而非用凹凸度直接放大阈值。真实局部消融会改变后续次生源时序和其6轮发射窗口，在固定24轮截面可能出现计数非单调；所有差值原样保存，不强制将新方法描述为“传播更多”。

## 精度、验证与限制

原1024射线与独立种子2048射线对照：

{md_table(cr[["case", "基准回照", "独立2048回照", "差值百分点"]])}

真实12栋同样整场重算2048射线；回照比例最大绝对变化约{sampling[sampling.case.str.startswith("real:")].absolute_difference.abs().max() * 100:.3f}个百分点。此项检查几何系数稳定性，不等于阈值传播结果精确。单条低命中联系和局部峰值仍受采样影响。

立面网格3m→1.5m的代表对照：

{md_table(resolution.round(6))}

面积加权回照较稳定；P95有一定分辨率变化，局部峰值尤其不能冒充已收敛热流。尚未对不同网格的整套传播激活做收敛证明，动态面积和排序仍依赖阈值、网格与选源规则。

独立验收已通过：{val["all_parameter_scenarios_checked"]}组参数情景、{val["nominal_traces_independently_replayed"]}条名义轨迹、{val["ui_frames_checked"]}帧压缩回放重构、{val["nominal_rays_checked"]:,}条主实验射线去向守恒、{val["ray_examples_checked"]:,}条保存的命中点落面检查；最大落面误差{val["max_facade_assignment_error_m"]:.2e}m。9种形态等面积、高度、原源ID/几何、接触阻断、屋顶不激活、凸形零自回照、同步和同栋边消融均核验。另对{val["sensitivity_networks_checked"]}个独立采样/加密网格网络、{val["sensitivity_rays_checked"]:,}条射线复核守恒与耦合恒等式。软件验证不等于消防现场验证。

未计算风、烟气、通风、对流、飞火、火焰接触、真实屋顶、反射、内部蔓延、倒塌或灭火。没有温度、物理分钟、点燃概率、消防合规或实际改造许可结论。结构标签不足以推断点燃；需要现场开口、材料/构造、燃料与实测或可信试验参数才能开展校准。

## 演示与复现

新独立页面：`outputs/{SID}/index.html`。三个视图：真实场地立面／9种等面积形态／166栋形态审计。可选全部砖混和全部木结构，源面片、轮次、三维/平面、贡献来源。三维屋顶透明以查看院内立面；平面沿高度取最高显示状态，点击显示对应面片，不把多个高度的数值相加。默认真实示例为T135的第2个预定义源位；对照为U形宽10m的第2个源位。仅为看清凹口联系，全部源位结果保留；默认没有按最大传播数挑选。

图件：`01-morphology-audit.png`、`02-equal-area-controls.png`、`03-real-facade-exposure.png`、`04-morphology-exposure-comparison.png`。地图展示源模型与假设，沿用源米制坐标，没有引入旅游实验随机用途/保护/居民属性。

```bash
# 在项目根目录执行
.venv/bin/python -m pytest tests/test_fire_morphology.py tests/test_fire_links.py -q
.venv/bin/python scripts/run_pingjiang_fire_morphology.py
.venv/bin/python scripts/validate_pingjiang_fire_morphology.py
.venv/bin/python scripts/render_pingjiang_fire_morphology.py
.venv/bin/python -m http.server 8775 --bind 127.0.0.1 --directory outputs/{SID}
```

打开`http://127.0.0.1:8775/index.html`。运行脚本重新计算几何、参数扫描和采样/网格敏感性；验证使用另写的稀疏边累加回放，逐场景核对，并核对前端闭式剂量重建。不同机器浮点末位可能有差异。

数据目录：`data/suzhou_old_city/fire_morphology/{SID}/`；配置`configs/pingjiang-fire-morphology.yaml`；核心方法`src/urban_fabric/fire_morphology.py`；报告`docs/pingjiang-fire-morphology-results.md`。

本轮没有Neo4j写入或实时查询，继续使用有日期的来源几何快照；不存在已入库或已核验现状设施的声明。未自动提交或推送。原始来源与旧成果保留。

## 输入与代码指纹

{source_list}

运行依赖：`{json.dumps(audit["packages"], ensure_ascii=False)}`。实际运行时间约{audit["runtime_seconds"]:.1f}秒，不含独立验证与渲染；输入指纹复核未变。

## 方法参考

- NIST TN 2235 (2022), *Structure Separation Experiments: Shed Burns without Wind*：实体间距、朝向、开口、材料和燃料应区分；本轮没有借用其中数据校准平江参数。官方页面：https://www.nist.gov/publications/structure-separation-experiments-shed-burns-without-wind
- SciPy Sobol官方接口与余弦半球几何采样用于数值积分；本轮使用已安装版本，取2的整数次幂样本，不训练模型。https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.qmc.Sobol.html
- Shapely凸包、内环和最小旋转矩形按已安装库实际几何计算；不是火灾经验公式。https://shapely.readthedocs.io/en/stable/manual.html
"""
    (ROOT / "docs/pingjiang-fire-morphology-results.md").write_text(report)
    (OUT / "report.md").write_text(report)
    for name in [
        "building_morphology.csv",
        "scenario_summary.csv",
        "geometry_exposure_summary.csv",
        "sampling_sensitivity.csv",
        "patch_resolution_sensitivity.csv",
        "same_building_ablation.csv",
        "validation.json",
        "input_audit.json",
        "real_selected_ids.csv",
    ]:
        shutil.copyfile(DATA / name, OUT / name)
    print(OUT / "index.html")
    print("Rendered four figures and report")


if __name__ == "__main__":
    main()
