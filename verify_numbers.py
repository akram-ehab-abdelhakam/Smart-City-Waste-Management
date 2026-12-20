"""Checks that the numbers shown by Simulation.html are exactly the model's numbers.

Run:  python verify_numbers.py
"""
import json
import os

from baseline import run_baseline
from make_viewer import rates_for, scenario
from model import WasteManagementModel

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)

html = open("Simulation.html", encoding="utf-8").read()
i = html.index("const DATA=") + 11
j = html.index(";\nconst G=", i)
DATA = json.loads(html[i:j])

ok = True
for pat, b, t in [("even", 12, 4), ("uneven", 9, 3), ("even", 15, 6)]:
    key = f"{pat}_{b}_{t}"
    fresh = scenario(b, t, pat, 42, 240)
    saved = DATA["sc"][key]["s"]
    norm = lambda d: {str(k): v for k, v in d.items()}
    same_f = fresh["f"] == saved["f"]
    same_w = norm(fresh["w"]) == saved["w"]
    same_p = norm(fresh["p"]) == saved["p"]
    ok = ok and same_f and same_w and same_p
    base = run_baseline(b, t, 42, 240, rates_for(pat, b))
    same_b = base["f"] == DATA["sc"][key]["b"]["f"]
    ok = ok and same_b
    print(f"{key}: snapshots identical={same_f}, winning bids identical={same_w}, "
          f"pickups identical={same_p}, fixed routes identical={same_b}")

# what the page shows at step 25 of the default scenario, against the model itself
sc = DATA["sc"]["even_12_4"]["s"]
f = sc["f"]
nt = len(sc["trucks"])
dist = 0
for a, b2 in zip(f[:26], f[1:26]):
    for k in range(nt):
        dist += abs(b2[1][k * 4] - a[1][k * 4]) + abs(b2[1][k * 4 + 1] - a[1][k * 4 + 1])
print("step 25 -> page shows: Collected", f[25][3], "| Full bins", f[25][5],
      "| Distance", dist)
print("step 25 pickups:", sc["p"].get("25") or "none at this step")

m = WasteManagementModel(n_bins=12, n_trucks=4, seed=42)
for _ in range(25):
    m.step()
full = sum(1 for b in m.bins if b.is_full)
print("live model after 25 steps: waste_collected", m.waste_collected, "| full bins", full)
ok = ok and [m.waste_collected, full, m.waste_overflow] == [f[25][3], f[25][5], f[25][7]]
print("ALL EQUAL" if ok else "MISMATCH")
