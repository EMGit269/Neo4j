"""Export a presentation plate from the self-contained Pingjiang screening page."""

import argparse
import json
from collections import Counter
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.patches import Rectangle
from shapely import from_geojson
from shapely.plotting import patch_from_polygon

INK = "#153d38"
MUTED = "#516964"
PAPER = "#f8f9f6"
DEFAULT = Path(__file__).resolve().parents[1] / "outputs/fire_joint_screening_20261214_v1"


def duration(seconds):
    minutes, remaining = divmod(round(seconds), 60)
    return f"{minutes}分{remaining:02}秒"


def outline(ax, shape, color, edge="none", lw=0):
    geom = from_geojson(json.dumps(shape))
    ax.add_patch(patch_from_polygon(geom, facecolor=color, edgecolor=edge, linewidth=lw))


def render(out):
    page = (out / "index.html").read_text()
    data = json.loads(
        page.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    )
    rows = data["buildings"]
    counts = Counter(b["class_5"] for b in rows)
    focus = [b for b in rows if b["both_networks_all_windows"]]
    colors = data["colors"]
    cut = data["cuts"]["5"]
    mpl.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": [
                "Hiragino Sans GB",
                "PingFang SC",
                "Noto Sans CJK SC",
                "Microsoft YaHei",
                "SimHei",
                "DejaVu Sans",
            ],
            "pdf.fonttype": 42,
        }
    )
    fig = plt.figure(figsize=(16, 9), facecolor=PAPER)

    def label(x, y, text, size=12, color=INK, align="left", bold=False):
        fig.text(
            x,
            y,
            text,
            fontsize=size,
            color=color,
            ha=align,
            va="center",
            fontweight="bold" if bold else "normal",
        )

    def rect(x, y, w, h, c):
        fig.add_artist(Rectangle((x, y), w, h, transform=fig.transFigure, facecolor=c, lw=0))

    label(0.031, 0.948, "平江片区  /  建筑间火灾蔓延与救援到达", 23, bold=True)
    label(
        0.967,
        0.948,
        f"全窗口 {len(rows):,} 栋   ·   逐栋起火 × 两种材料   /   2026.12",
        13,
        MUTED,
        "right",
    )
    rect(0.032, 0.898, 0.936, 0.002, "#9aafaa")
    ax = fig.add_axes([0.022, 0.102, 0.479, 0.768], facecolor="#fffefc")
    x0, y0, x1, y1 = data["bounds"]
    ax.set(xlim=(x0, x1), ylim=(y0, y1), aspect="equal", xticks=[], yticks=[])
    for spine in ax.spines.values():
        spine.set_color("#d5dedb")
    for g in data["water"]:
        outline(ax, g, "#bddfe9")
    lines = [r["geometry"]["coordinates"] for r in data["roads"]]
    ax.add_collection(LineCollection(lines, colors="#d7cebb", linewidths=0.85, zorder=0.95))
    for b in rows:
        outline(ax, b["geometry"], colors[b["class_5"]], "#fffefc", 0.29)
    offsets = {
        "T163": (79, -52),
        "X0280": (-75, 58),
        "X0282": (-80, -37),
        "X0497": (97, 63),
        "X0474": (114, 7),
        "X0659": (115, -49),
    }
    for b in focus:
        key = b["building_id"]
        x, y = b["point"]
        dx, dy = offsets.get(key, (60, 60))
        ax.plot(x, y, "o", ms=5.3, mfc="white", mec=INK, mew=1.2, zorder=4)
        ax.annotate(
            key,
            (x, y),
            xytext=(x + dx, y + dy),
            fontsize=10,
            color="white",
            ha="center",
            va="center",
            bbox=dict(boxstyle="round,pad=.24", fc=INK, ec="none"),
            arrowprops=dict(arrowstyle="-", color=INK, lw=1.1),
            zorder=3,
        )
    ax.add_patch(Rectangle((8, 7), 135, 58, fc="white", alpha=0.95, lw=0, zorder=4))
    ax.plot([24, 124], [22, 22], lw=2, color=INK, zorder=5)
    ax.text(74, 36, "100 m", color=INK, ha="center", fontsize=10, zorder=5)
    ax.text(
        940, 28, "↑ N", color=INK, ha="right", fontsize=11, bbox=dict(fc="white", ec="none", pad=2)
    )

    label(
        0.515,
        0.85,
        f"{counts[0]} 栋波及多且到达慢，另有 {counts[4]} 栋波及多、接驳待核",
        17,
        bold=True,
    )
    label(
        0.515,
        0.803,
        f"5 个模型分钟内，砖混波及至少 {cut['masonry_cut']} 栋且木结构至少 {cut['timber_cut']} 栋。"
        f"到达快慢以约 {duration(cut['travel_cut_seconds'])} 为界。",
        11.25,
        MUTED,
    )
    xs = [0.69, 0.799, 0.908]
    for x, name in zip(xs, ["到达较慢", "到达较快", "接驳待核"], strict=True):
        label(x, 0.743, name, 12, MUTED, "center")
    for y, name, indices in [(0.683, "两情景均波及多", [0, 1, 4]), (0.609, "其余建筑", [2, 3, 5])]:
        label(0.515, y, name, 12.5)
        for i, x in zip(indices, xs, strict=True):
            rect(x - 0.052, y - 0.033, 0.104, 0.065, colors[i])
            label(x, y, str(counts[i]), 18, "white" if i in [0, 2, 4] else INK, "center", True)
    label(0.515, 0.539, "每个数字代表起火建筑的数量。图上建筑颜色与表格一一对应。", 11, MUTED)
    label(0.515, 0.473, f"三个时窗、两套路网下均入选的 {len(focus)} 栋", 16, bold=True)
    columns = [0.519, 0.651, 0.741, 0.845, 0.961]
    for i, name in enumerate(["起火点", "砖混波及", "木结构波及", "最快到达", "其中跑步距离"]):
        label(columns[i], 0.421, name, 11, MUTED, "left" if i == 0 else "right")
    for j, b in enumerate(focus):
        y = 0.373 - j * 0.047
        if j % 2 == 0:
            rect(0.515, y - 0.022, 0.451, 0.045, "#e8efeb")
        values = [
            b["building_id"],
            f"{b['masonry_n5']} 栋",
            f"{b['timber_n5']} 栋",
            duration(b["seconds"]),
            f"{b['run_m']:.0f} m",
        ]
        for i, value in enumerate(values):
            label(columns[i], y, value, 12, INK, "left" if i == 0 else "right", i == 0)
    rect(0.032, 0.078, 0.936, 0.0015, "#9aafaa")
    label(
        0.032,
        0.043,
        "波及按新增达到模型受热阈值的楼数计。到达按两站四种组合取最短行程。"
        "两项各取第 80 百分位，计时起点不同，结果仅供踏勘筛选。",
        11,
        MUTED,
    )
    label(0.967, 0.043, "平江图谱与路径导出   /   12.06–07", 10.5, MUTED, "right")
    for ext in ("png", "pdf"):
        fig.savefig(out / f"screening.{ext}", dpi=180)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT)
    render(parser.parse_args().out)
