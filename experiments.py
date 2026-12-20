"""Runs the parameter experiments of the report and saves tables and charts to ./results.

    vary_trucks       12 bins, 2 to 7 trucks                        (200 steps)
    vary_bins         3 trucks, 6 to 18 bins                        (200 steps)
    vary_wait_weight  how much waiting counts in the truck utility  (240 steps)
    vary_threshold    fill level at which a bin calls               (240 steps)
    vary_capacity     truck capacity, smart and traditional         (240 steps)
"""
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from compare import SEEDS, average, smart, traditional
from model import WasteManagementModel

STEPS = 200
TUNING_SEEDS = range(101, 131)   # not used by any other experiment
PATTERNS = ("even", "uneven")


def fleet_run(n_bins, n_trucks, seed):
    """One 200-step run, measured with the DataCollector of the model."""
    m = WasteManagementModel(n_bins=n_bins, n_trucks=n_trucks, seed=seed)
    for _ in range(STEPS):
        m.step()
    d = m.datacollector.get_model_vars_dataframe()
    return dict(bins=n_bins, trucks=n_trucks, seed=seed,
                collected=m.waste_collected, dumped=m.waste_dumped,
                overflow=m.waste_overflow, avg_full_bins=d.FullBins.mean(),
                max_queue=d.LandfillQueue.max(), utilization=d.TruckUtilization.mean())


def fleet_sweep(configs):
    return average([fleet_run(b, t, s) for b, t in configs for s in SEEDS], ["bins", "trucks"])


def bids_with_penalty(bins, trucks, pattern, seed, capacity):
    """Share of the bids whose load penalty is not zero (percent)."""
    from make_viewer import rates_for
    m = WasteManagementModel(n_bins=bins, n_trucks=trucks, seed=seed, truck_capacity=capacity)
    for b, r in zip(m.bins, rates_for(pattern, bins, seed) or []):
        b.generation_rate = r
    total = loaded = 0
    for _ in range(240):
        m.step()
        for e in m.events:
            if e["type"] == "cfp":
                total += len(e["bids"])
                loaded += sum(1 for b in e["bids"] if b["pen"] > 0)
    return 100 * loaded / max(1, total)


def wait_weight_sweep():
    rows = [dict(wait_weight=w, seed=s, **smart(b, t, p, s, wait_weight=w))
            for w in (0, 0.25, 0.5, 1, 2, 5)
            for p in PATTERNS for b, t in ((12, 4), (15, 6)) for s in TUNING_SEEDS]
    return average(rows, ["wait_weight"])


def threshold_sweep():
    rows = []
    for p in PATTERNS:
        for b, t in ((12, 4), (12, 6), (15, 6)):
            for s in SEEDS:
                for level in (0.5, 0.6, 0.7, 0.8, 0.9):
                    rows.append(dict(pattern=p, bins=b, trucks=t, system=f"smart {level:.0%}",
                                     seed=s, **smart(b, t, p, s, threshold=level)))
                rows.append(dict(pattern=p, bins=b, trucks=t, system="traditional",
                                 seed=s, **traditional(b, t, p, s)))
    return average(rows, ["pattern", "bins", "trucks", "system"])


def capacity_sweep():
    rows = []
    for p in PATTERNS:
        for b, t in ((12, 4), (15, 6)):
            for capacity in (100, 200, 300):
                for s in SEEDS:
                    key = dict(pattern=p, bins=b, trucks=t, capacity=capacity, seed=s)
                    rows.append(dict(**key, system="traditional", penalty_bids=0.0,
                                     **traditional(b, t, p, s, capacity)))
                    rows.append(dict(**key, system="smart",
                                     penalty_bids=bids_with_penalty(b, t, p, s, capacity),
                                     **smart(b, t, p, s, truck_capacity=capacity)))
    return average(rows, ["pattern", "bins", "trucks", "capacity", "system"])


def line(ax, x, y, color, title, xlabel):
    ax.plot(x, y, "o-", color=color, lw=2)
    ax.set_title(title, fontsize=10.5)
    ax.set_xlabel(xlabel)
    ax.grid(alpha=.3)


def main():
    os.makedirs("results", exist_ok=True)
    tables = {
        "vary_trucks": fleet_sweep([(12, t) for t in range(2, 8)]),
        "vary_bins": fleet_sweep([(n, 3) for n in range(6, 19, 3)]),
        "vary_wait_weight": wait_weight_sweep(),
        "vary_threshold": threshold_sweep(),
        "vary_capacity": capacity_sweep(),
    }
    for name, table in tables.items():
        table.round(4).to_csv(f"results/{name}.csv", index=False)
        print(f"\n{name}\n{table.round(2).to_string(index=False)}")

    a, b, w = tables["vary_trucks"], tables["vary_bins"], tables["vary_wait_weight"]
    fig, ax = plt.subplots(1, 2, figsize=(10, 3.8))
    line(ax[0], a.trucks, a.avg_full_bins, "#c62828", "12 bins: average full bins", "Trucks")
    line(ax[1], b.bins, b.avg_full_bins, "#1565c0", "3 trucks: average full bins", "Bins")
    fig.tight_layout()
    fig.savefig("results/sweeps.png", dpi=200)

    fig, ax = plt.subplots(1, 2, figsize=(10, 3.8))
    line(ax[0], w.wait_weight, w.max_wait, "#c62828", "Longest wait of a bin (steps)", "Wait weight")
    line(ax[1], w.wait_weight, w.collected, "#2e7d32", "Waste collected (units)", "Wait weight")
    for x in ax:
        x.axvline(0.5, color="#555", ls="--", lw=1)
        x.annotate("chosen: 0.5", (0.5, 0.9), xycoords=("data", "axes fraction"),
                   xytext=(6, 0), textcoords="offset points", fontsize=9)
    fig.tight_layout()
    fig.savefig("results/wait_weight.png", dpi=200)


if __name__ == "__main__":
    main()
