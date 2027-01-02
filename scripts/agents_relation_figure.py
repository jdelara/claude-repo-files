"""Figure: how root CLAUDE.md and AGENTS.md files are connected in the curated subset.

Reads the ``interop.root_pair_relation`` counts of ``results/repo_context/summary.json``
(written by ``repo_context_analysis.py``) and draws one horizontal bar per relation,
coloured by what Claude Code receives from AGENTS.md when it starts in the root folder.

Usage:
    python scripts/agents_relation_figure.py [--summary PATH] [--output PATH.pdf]
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SUMMARY = ROOT / "results" / "repo_context" / "summary.json"
DEFAULT_OUTPUT = ROOT / "results" / "agents_relation.pdf"

# What Claude Code gets from AGENTS.md, from the most to the least. Fill lightness and
# texture both encode the order, so the groups stay apart in print and in greyscale:
# solid dark, hatched, and empty (outline only).
INK = "#08306B"
GROUPS = (
    ("full", "Read", {"facecolor": INK, "hatch": None}),
    ("pointer", "May be read", {"facecolor": "#C6DBEF", "hatch": "////"}),
    ("none", "Ignored", {"facecolor": "white", "hatch": None}),
)

# Relation key in summary.json -> (bar label, group). Relations sharing a label are added up.
RELATIONS = {
    "import": ("Import (@AGENTS.md)", "full"),
    "symlink": ("Symbolic link", "full"),
    "identical_copy": ("Identical copy", "full"),
    "prose_pointer_in_claude_md": ("Redirection in CLAUDE.md", "pointer"),
    "mention_in_claude_md": ("Mention in CLAUDE.md", "pointer"),
    "unconnected": ("No connection", "none"),
    "prose_pointer_in_agents_md": ("Reference in AGENTS.md only", "none"),
    "mention_in_agents_md": ("Reference in AGENTS.md only", "none"),
}
OMITTED = {"unknown"}


@dataclass(frozen=True)
class Bar:
    label: str
    group: str
    count: int
    total: int

    @property
    def pct(self) -> float:
        return 100 * self.count / self.total


def load_bars(summary: dict) -> tuple[list[Bar], int, int]:
    """Return the bars in drawing order, the number of pairs and the number omitted."""
    relations = summary["interop"]["root_pair_relation"]
    unexpected = set(relations) - set(RELATIONS) - OMITTED
    if unexpected:
        raise ValueError(f"relations without a label: {sorted(unexpected)}")
    total = summary["interop"]["repos_with_root_pair"]["n"]
    counts: dict[tuple[str, str], int] = {}
    for key, value in relations.items():
        if key in RELATIONS:
            counts[RELATIONS[key]] = counts.get(RELATIONS[key], 0) + value["n"]
    omitted = sum(relations[key]["n"] for key in OMITTED if key in relations)
    if sum(counts.values()) + omitted != total:
        raise ValueError("relation counts do not add up to the number of pairs")
    order = [name for name, _, _ in GROUPS]
    bars = [Bar(label, group, n, total) for (label, group), n in counts.items()]
    bars.sort(key=lambda bar: (order.index(bar.group), -bar.count))
    return bars, total, omitted


def save_figure(bars: list[Bar], total: int, output: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    matplotlib.rcParams.update({"font.family": "DejaVu Sans", "font.size": 8.5, "pdf.fonttype": 42, "ps.fonttype": 42})
    styles = {name: style for name, _, style in GROUPS}
    matplotlib.rcParams["hatch.color"] = INK
    matplotlib.rcParams["hatch.linewidth"] = 0.7
    figure, axis = plt.subplots(figsize=(3.4, 2.1))
    positions = list(range(len(bars)))[::-1]
    for y, bar in zip(positions, bars):
        style = styles[bar.group]
        axis.barh(y, bar.pct, height=0.68, facecolor=style["facecolor"], hatch=style["hatch"],
                  edgecolor=INK, linewidth=0.8)
    for y, bar in zip(positions, bars):
        axis.text(bar.pct + 0.6, y, f"{bar.pct:.2f}% ({bar.count:,})", va="center", fontsize=7.5, color="#222222")
    axis.set_yticks(positions, [bar.label for bar in bars])
    limit = max(bar.pct for bar in bars) * 1.34
    axis.set_xlim(0, limit)
    axis.set_xticks(range(0, int(limit) + 1, 10))
    axis.xaxis.set_major_formatter(lambda value, _: f"{value:.0f}%")
    axis.set_xlabel(f"% of repositories with both files in the root folder (n={total:,})")
    axis.xaxis.grid(True, color="#E5E5E5", linewidth=0.6)
    axis.set_axisbelow(True)
    for side in ("top", "right"):
        axis.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        axis.spines[side].set_color("#777777")
    axis.tick_params(axis="both", colors="#333333", length=3)
    axis.tick_params(axis="y", length=0)
    axis.legend(handles=[Patch(facecolor=style["facecolor"], hatch=style["hatch"], edgecolor=INK, linewidth=0.8,
                               label=label) for _, label, style in GROUPS],
                loc="lower left", bbox_to_anchor=(0, 1.0),
                ncol=3, fontsize=7.3, frameon=False, handlelength=1.6, handleheight=1.0, columnspacing=1.0, alignment="left",
                borderaxespad=0.6, borderpad=0)
    figure.tight_layout(pad=0.3)
    box = axis.get_position()  # centre the long label on the whole drawing, not on the axis
    axis.xaxis.label.set_x((0.61 - box.x0) / box.width)
    output.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output, bbox_inches="tight", pad_inches=0.01)
    plt.close(figure)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--summary", type=Path, default=DEFAULT_SUMMARY)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    bars, total, omitted = load_bars(json.loads(args.summary.read_text(encoding="utf-8")))
    save_figure(bars, total, args.output)
    for bar in bars:
        print(f"{bar.group:8} {bar.label:40} {bar.count:6,} {bar.pct:6.2f}%")
    print(f"pairs {total:,}; omitted as unknown {omitted:,}; written {args.output}")


if __name__ == "__main__":
    main()
