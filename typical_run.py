"""One run of the smart system: the "typical run" figure of the report and the slides.

    python typical_run.py      # 12 bins, 4 trucks, 200 steps, seed 1
"""
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from model import WasteManagementModel

BINS, TRUCKS, STEPS, SEED = 12, 4, 200, 1


def main():
    m = WasteManagementModel(n_bins=BINS, n_trucks=TRUCKS, seed=SEED)
    for _ in range(STEPS):
        m.step()
    d = m.datacollector.get_model_vars_dataframe()
    os.makedirs("results", exist_ok=True)
    d.to_csv("results/typical_run.csv", index_label="step")
    print(f"collected {m.waste_collected}, dumped {m.waste_dumped}, "
          f"overflow {m.waste_overflow}, landfill visits {m.landfill.processed_trucks}, "
          f"max queue {d.LandfillQueue.max()}, average full bins {d.FullBins.mean():.2f}")

    fig, ax = plt.subplots(1, 2, figsize=(10, 3.8))
    ax[0].plot(d.Collected, color="#2e7d32", lw=2, label="Collected")
    ax[0].plot(d.Dumped, color="#37474f", lw=2, label="Dumped")
    ax[0].set_title("Cumulative waste (units)", fontsize=10.5)
    ax[1].plot(d.FullBins, color="#c62828", lw=1.8, label="Full bins")
    ax[1].plot(d.LandfillQueue, color="#1565c0", lw=1.5, label="Landfill queue")
    ax[1].set_title("Full bins and landfill queue", fontsize=10.5)
    for x in ax:
        x.set_xlabel("Step")
        x.grid(alpha=.3)
        x.legend(fontsize=9)
    ax[1].set_ylim(0, BINS)
    fig.tight_layout()
    fig.savefig("results/typical_run.png", dpi=200)


if __name__ == "__main__":
    main()
