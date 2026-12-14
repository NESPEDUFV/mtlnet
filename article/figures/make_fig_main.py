"""Figure 2 of the JISA article: paired differences of ST-MTLNet against the DGI baseline, three tasks.

Data: fig_main_data.csv, whose values are those of the main-comparison and category-classification tables
of the article (verdict files of docs/studies/jisa_extension/results/). Nothing is computed here.
Usage: python make_fig_main.py [preview.png]
(v2, two panels: make_fig_main_v2_two_panels.py.bak)
"""
import csv, sys, os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

HERE = os.path.dirname(os.path.abspath(__file__))
# Datasets from the smallest to the largest by check-ins (millions), from the dataset table
# (docs/studies/jisa_extension/DATASET_COUNTS_2026-11-13.md).
ORDER = ["Alabama", "Arizona", "Istanbul", "Florida", "California", "Texas"]
SIZES = {"Alabama": "0.11M", "Arizona": "0.24M", "Istanbul": "0.46M", "Florida": "1.41M",
         "California": "3.17M", "Texas": "4.09M"}
SERIES = {"SIREN": dict(color="#0072B2", marker="o", dy=0.0)}
INK, MUTED, GRID, SEP, BAND = "#1a1a1a", "#5f5f5f", "#e6e6e6", "#bdbdbd", "#e9e9e9"

plt.rcParams.update({"font.family": "Times New Roman", "font.size": 8, "axes.edgecolor": MUTED,
                     "axes.linewidth": 0.6, "xtick.color": MUTED, "ytick.color": INK,
                     "xtick.labelsize": 7.5, "ytick.labelsize": 8, "pdf.fonttype": 42})

rows = [r for r in csv.DictReader(open(os.path.join(HERE, "fig_main_data.csv"))) if r["encoder"] in SERIES]
assert len(rows) == len(ORDER), len(rows)
ypos = {d: i for i, d in enumerate(ORDER)}

fig, axes = plt.subplots(1, 3, figsize=(6.9, 2.3), sharey=True,
                         gridspec_kw=dict(wspace=0.07, left=0.148, right=0.988, top=0.72, bottom=0.185))
# key, title, x label, x limits, x of the "not available" note, both directions shown
panels = [("reg", "Next region", "difference in Acc@10 (points)", (-2.0, 32.0), 1.3, False),
          ("cat", "Next category", "difference in macro-F1 (points)", (-4.6, 4.6), -4.4, True),
          ("cls", "Category classification", "difference in macro-F1 (points)", (-4.6, 4.6), -4.4, True)]
arrow = dict(arrowstyle="-|>,head_width=0.22,head_length=0.45", lw=0.8, color=INK, shrinkA=0, shrinkB=0)
for ax, (key, title, xlabel, xlim, xnote, both) in zip(axes, panels):
    ax.axvspan(-1, 1, color=BAND, lw=0, zorder=0)
    ax.axvline(0, color=INK, lw=0.8, zorder=1)
    for i in range(1, len(ORDER)):                      # one row per dataset
        ax.axhline(i - 0.5, color=SEP, lw=0.6, zorder=1)
    for r in rows:
        s = SERIES[r["encoder"]]
        y = ypos[r["dataset"]] + s["dy"]
        x = float(r[key + "_delta"])
        ax.plot([float(r[key + "_lo"]), float(r[key + "_hi"])], [y, y], color=s["color"], lw=1.5,
                solid_capstyle="butt", zorder=2)
        ax.plot(x, y, s["marker"], ms=4.6 if s["marker"] != "D" else 4.0, mfc=s["color"], mec="white", mew=0.6,
                zorder=3)
    ax.set_xlim(*xlim)
    ax.set_xlabel(xlabel, color=INK, fontsize=7.8)
    ax.xaxis.grid(True, color=GRID, lw=0.5, zorder=0)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.tick_params(axis="y", length=0)
    ax.tick_params(axis="x", length=2.5, width=0.5)
    # title and reading direction, above the plot area
    ax.text(0.0, 1.135, title, transform=ax.transAxes, ha="left", va="bottom", fontsize=8.6, fontweight="bold",
            color=INK)
    ax.text(0.945, 1.02, "ST-MTLNet better", transform=ax.transAxes, ha="right", va="bottom", fontsize=7.2, color=INK)
    ax.annotate("", xy=(1.0, 1.05), xytext=(0.957, 1.05), xycoords="axes fraction", arrowprops=arrow,
                annotation_clip=False)
    if both:
        ax.text(0.055, 1.02, "DGI better", transform=ax.transAxes, ha="left", va="bottom", fontsize=7.2, color=INK)
        ax.annotate("", xy=(0.0, 1.05), xytext=(0.043, 1.05), xycoords="axes fraction", arrowprops=arrow,
                    annotation_clip=False)
axes[0].set_ylim(len(ORDER) - 0.5, -0.5)
axes[0].set_yticks(range(len(ORDER)))
axes[0].set_yticklabels([f"{d} ({SIZES[d]})" for d in ORDER])
handles = [plt.Line2D([], [], color=s["color"], marker=s["marker"], ms=4.6, mec="white", mew=0.6, lw=1.5,
                      label="ST-MTLNet minus the DGI baseline, with 90% interval") for name, s in SERIES.items()]
handles.append(Patch(facecolor=BAND, edgecolor="none", label="within one point"))
fig.legend(handles=handles, loc="upper center", ncol=2, frameon=False, fontsize=7.6, handlelength=1.9,
           bbox_to_anchor=(0.5, 1.012), columnspacing=1.5, handletextpad=0.5)
fig.savefig(os.path.join(HERE, "fig_main.pdf"))
if len(sys.argv) > 1:
    fig.savefig(sys.argv[1], dpi=300)
