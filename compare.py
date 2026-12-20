"""Compares the smart multi-agent system with traditional fixed routes.

Same city, same bins, same trucks, same fill rates, 10 random seeds, 240 steps.
Writes results/compare.csv and results/compare.png.
"""
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from agents import FULL_LEVEL
from baseline import run_baseline
from make_viewer import rates_for, scenario

STEPS, SEEDS = 240, range(1, 11)
SETUPS = [(9, 3), (12, 3), (12, 4), (12, 6), (15, 6)]
COLORS = {"traditional": "#fb8c00", "smart": "#2e7d32"}


def measures(sc: dict) -> dict:
    """The numbers of one run, taken from its snapshots (see scenario())."""
    frames, n_trucks, n_bins = sc["f"], len(sc["trucks"]), len(sc["bins"])
    distance = sum(abs(b[1][k * 4] - a[1][k * 4]) + abs(b[1][k * 4 + 1] - a[1][k * 4 + 1])
                   for a, b in zip(frames, frames[1:]) for k in range(n_trucks))
    # Every period a bin spends at 80% or more. A period that is still open at
    # the end of the run counts too, otherwise a forgotten bin would not show.
    since, waits = [None] * n_bins, []
    for i, frame in enumerate(frames):
        for j, level in enumerate(frame[0]):
            if level >= 100 * FULL_LEVEL:
                since[j] = i if since[j] is None else since[j]
            elif since[j] is not None:
                waits.append(i - since[j])
                since[j] = None
    waits += [len(frames) - 1 - s for s in since if s is not None]
    last = frames[-1]
    return dict(collected=last[3], overflow=last[7],
                avg_full=sum(f[5] for f in frames) / len(frames),
                avg_wait=sum(waits) / len(waits) if waits else 0,
                max_wait=max(waits, default=0), distance=distance,
                per_distance=last[3] / max(1, distance), wasted=last[6])


def smart(bins, trucks, pattern, seed, **settings):
    return measures(scenario(bins, trucks, pattern, seed, STEPS, **settings))


def traditional(bins, trucks, pattern, seed, truck_capacity=100):
    return measures(run_baseline(bins, trucks, seed, STEPS,
                                 rates_for(pattern, bins, seed), truck_capacity))


def average(rows: list[dict], keys: list[str]) -> pd.DataFrame:
    """Mean over the seeds, keeping the order in which the setups were run."""
    return pd.DataFrame(rows).drop(columns="seed").groupby(keys, sort=False).mean().reset_index()


def bars(ax, data, column, title):
    """Two bars per setup: traditional and smart."""
    for shift, system in ((-0.2, "traditional"), (0.2, "smart")):
        part = data[data.system == system]
        ax.bar([i + shift for i in range(len(part))], part[column], 0.38,
               color=COLORS[system], label=system)
    ax.set_xticks(range(len(part)))
    ax.set_xticklabels([f"{b} bins\n{t} trucks" for b, t in zip(part.bins, part.trucks)], fontsize=8)
    ax.set_title(title, fontsize=10)
    ax.grid(alpha=.3, axis="y")
    ax.set_axisbelow(True)


def main():
    rows = []
    for pattern in ("even", "uneven"):
        for bins, trucks in SETUPS:
            for seed in SEEDS:
                for system, run in (("traditional", traditional), ("smart", smart)):
                    rows.append(dict(pattern=pattern, bins=bins, trucks=trucks, system=system,
                                     seed=seed, **run(bins, trucks, pattern, seed)))
    df = average(rows, ["pattern", "bins", "trucks", "system"])
    os.makedirs("results", exist_ok=True)
    df.round(4).to_csv("results/compare.csv", index=False)
    print(df.round(2).to_string(index=False))

    data = df[df.pattern == "uneven"]
    fig, axes = plt.subplots(2, 2, figsize=(10, 6.6))
    for ax, (column, title) in zip(axes.flat, [
            ("overflow", "Overflow, units lost (lower is better)"),
            ("per_distance", "Waste per cell driven (higher is better)"),
            ("wasted", "Wasted visits (lower is better)"),
            ("max_wait", "Longest wait, steps (lower is better)")]):
        bars(ax, data, column, title)
    handles, labels = axes[0][0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=2, fontsize=10, frameon=False)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig("results/compare.png", dpi=200)


if __name__ == "__main__":
    main()
