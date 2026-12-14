"""Figure 1 of the JISA article: ST-MTLNet at a glance (conceptual, colour).
Usage: python make_fig_overview.py [preview.png]
"""
import os, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Circle

HERE = os.path.dirname(os.path.abspath(__file__))
plt.rcParams.update({"font.family": "Times New Roman", "font.size": 8, "pdf.fonttype": 42,
                     "mathtext.fontset": "stix"})
INK, MUTED = "#1a1a1a", "#5a5a5a"
SP = dict(fc="#FBE7C6", ec="#B8720A")   # spatial
TM = dict(fc="#D8E8F6", ec="#1F6FB2")   # temporal
HG = dict(fc="#DDEFD8", ec="#2E7D32")   # hierarchical
NT = dict(fc="#EEEEEE", ec="#6b6b6b")   # network
IN = dict(fc="#FFFFFF", ec="#8a8a8a")   # raw inputs / outputs

fig = plt.figure(figsize=(6.9, 2.5))
ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 100); ax.set_ylim(0, 36.2); ax.axis("off")

def box(x, y, w, h, text, st, fs=8, bold=False, ls="-", lw=0.9, color=INK, pad=0.6):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={pad}", fc=st["fc"],
                                ec=st["ec"], lw=lw, ls=ls, zorder=2))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=fs, color=color,
            fontweight="bold" if bold else "normal", linespacing=1.15, zorder=3)

def arrow(x0, y0, x1, y1, ls="-", color=MUTED, rad=0.0):
    ax.annotate("", xy=(x1, y1), xytext=(x0, y0), zorder=1,
                arrowprops=dict(arrowstyle="-|>,head_width=0.22,head_length=0.45", lw=0.8, color=color, ls=ls,
                                shrinkA=0, shrinkB=0, connectionstyle=f"arc3,rad={rad}"))

rows = [28.2, 19.8, 11.4]; h = 6.6
# raw inputs
for y, t in zip(rows, ["Coordinates\nof the place", "Time of\nthe check-in", "Places, regions,\nvisit sequences"]):
    box(0.8, y - h / 2, 13.4, h, t, IN, fs=7.5)
# encoders
ax.add_patch(FancyBboxPatch((16.4, 6.6), 22.2, 27.4, boxstyle="round,pad=0,rounding_size=0.8", fc="none",
                            ec="#9a9a9a", lw=0.7, ls=(0, (4, 3)), zorder=0))
ax.text(27.5, 34.9, "Encoders, trained beforehand and frozen", ha="center", va="center", fontsize=7.5, color=MUTED)
enc = [("Spatial encoder", "SIREN", SP), ("Temporal encoder", "Time2Vec", TM),
       ("Hierarchical encoder", "HGI: place, region, city", HG)]
for y, (a, b, st) in zip(rows, enc):
    box(17.6, y - h / 2, 19.8, h, "", st)
    ax.text(27.5, y + 1.25, a, ha="center", va="center", fontsize=8, fontweight="bold", color=INK, zorder=3)
    ax.text(27.5, y - 1.45, b, ha="center", va="center", fontsize=7.3, color=INK, zorder=3)
    arrow(14.2, y, 17.6, y)
# concatenation
cx, cy = 43.0, rows[1]
ax.add_patch(Circle((cx, cy), 1.75, fc="white", ec=INK, lw=0.9, zorder=2))
ax.text(cx, cy - 0.05, r"$\Vert$", ha="center", va="center", fontsize=9, color=INK, zorder=3)
ax.text(cx + 1.5, cy - 3.5, "192-d", ha="center", va="center", fontsize=7.2, color=MUTED)
for y, r in zip(rows, [-0.18, 0.0, 0.18]):
    arrow(37.4, y, cx - 1.75 * (0.75 if y != cy else 1.0), cy + (1.2 if y > cy else -1.2 if y < cy else 0), rad=r)
# network
ax.add_patch(FancyBboxPatch((47.2, 6.6), 33.6, 27.4, boxstyle="round,pad=0,rounding_size=0.8", fc="none",
                            ec="#9a9a9a", lw=0.7, ls=(0, (4, 3)), zorder=0))
ax.text(64.0, 34.9, "Multitask model (MTLnet), trained on the three tasks", ha="center", va="center",
        fontsize=7.5, color=MUTED)
box(48.6, 8.1, 9.4, 23.4, "Task\nencoders\nand FiLM", NT, fs=7.8)
box(60.2, 8.1, 9.4, 23.4, "Shared\nblocks", NT, fs=7.8)
arrow(cx + 1.75, cy, 48.6, cy)
arrow(58.0, cy, 60.2, cy)
outs = ["Category of the place", "Category of the next visit", "Region of the next visit"]
for y, t in zip(rows, outs):
    box(71.8, y - 2.6, 7.6, 5.2, "Head", NT, fs=7.5)
    arrow(69.6, y, 71.8, y)
    arrow(79.4, y, 83.0, y)
    box(83.0, y - h / 2, 16.2, h, t.replace(" of the ", "\nof the "), IN, fs=7.6)
ax.text(91.1, rows[2] - h / 2 - 1.5, "added in this article", ha="center", va="center", fontsize=7, color=MUTED,
        style="italic")
# baseline
box(0.8, 0.7, 36.6, 4.6, "Baseline (DGI): one graph embedding per place, 64-d", IN, fs=7.4, ls=(0, (3, 2)), color=MUTED)
ax.annotate("", xy=(53.3, 8.1), xytext=(37.4, 3.0), zorder=1,
            arrowprops=dict(arrowstyle="-|>,head_width=0.22,head_length=0.45", lw=0.8, color=MUTED, ls=(0, (3, 2)),
                            shrinkA=0, shrinkB=0, connectionstyle="angle,angleA=0,angleB=90,rad=2"))
ax.text(45.4, 1.5, "replaces the three inputs", ha="center", va="center", fontsize=7, color=MUTED, style="italic")
fig.savefig(os.path.join(HERE, "fig_overview.pdf"))
if len(sys.argv) > 1:
    fig.savefig(sys.argv[1], dpi=300)
