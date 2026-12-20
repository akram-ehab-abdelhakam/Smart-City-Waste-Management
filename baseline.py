"""Traditional waste collection: every truck follows a FIXED route and visits its bins in order,
whether the bins are full or not. It runs on exactly the same city, bins and fill rates as the
smart multi-agent system, so the two can be compared fairly.

Assumptions (kept simple on purpose):
- bins are shared between trucks in nearest-neighbour order starting at the landfill
- a truck goes to the landfill when it is at least 75% loaded
- the landfill can serve several trucks in the same step (no queue), which favours this baseline
"""
from model import WasteManagementModel

STATES = ["idle", "to_bin", "collecting", "to_landfill", "queued", "dumping"]
WASTED_BELOW = 50    # a pickup of fewer units is a wasted visit
DUMP_AT = 0.75       # a truck drives to the landfill from this load on


class FixedRouteTruck:
    def __init__(self, uid, start, route, capacity=100):
        self.uid, self.pos, self.route, self.capacity = uid, start, route, capacity
        self.load, self.idx, self.state = 0, 0, "to_bin" if route else "idle"
        # Cells driven and steps spent to reach the bin the truck is going to.
        self.travel, self.t0 = 0, 0


def nearest_neighbour_route(bins, start):
    left, route, cur = list(bins), [], start
    while left:
        nxt = min(left, key=lambda b: abs(b.pos[0] - cur[0]) + abs(b.pos[1] - cur[1]))
        route.append(nxt); left.remove(nxt); cur = nxt.pos
    return route


def run_baseline(n_bins, n_trucks, seed, steps, rates=None, truck_capacity=100):
    m = WasteManagementModel(n_bins=n_bins, n_trucks=0, seed=seed)
    if rates:
        for b, r in zip(m.bins, rates):
            b.generation_rate = r
    lf = m.landfill.pos
    tour = nearest_neighbour_route(m.bins, lf)
    # Cut the tour into one contiguous block per truck, as evenly as possible,
    # so that every truck gets a route (15 bins and 6 trucks -> 3,3,3,2,2,2).
    n = max(1, n_trucks)
    base, extra = divmod(len(tour), n)
    chunks, start = [], 0
    for i in range(n):
        take = base + (1 if i < extra else 0)
        chunks.append(tour[start:start + take])
        start += take
    trucks = [FixedRouteTruck(100 + k, lf, chunks[k], truck_capacity) for k in range(n_trucks)]
    sc = {"bins": [[b.unique_id, b.pos[0], b.pos[1], b.generation_rate] for b in m.bins], "trucks": [t.uid for t in trucks],
          "landfill": list(lf), "f": [], "w": {}, "e": {},
          "routes": [[b.unique_id for b in c] for c in chunks]}
    collected = dumped = unnecessary = 0

    def snap():
        flat = []
        for t in trucks:
            flat += [t.pos[0], t.pos[1], STATES.index(t.state), t.load]
        return [[b.waste_level for b in m.bins], flat, 0, collected, dumped,
                sum(1 for b in m.bins if b.is_full), unnecessary, m.waste_overflow]

    sc["f"].append(snap())
    for step in range(1, steps + 1):
        m.step()
        ev = []
        for t in trucks:
            if t.state == "idle":
                continue
            if t.state == "to_bin":
                tgt = t.route[t.idx]
                if t.pos != tgt.pos:
                    t.pos = m.find_road_path(t.pos, tgt.pos)[0]
                    t.travel += 1
                if t.pos == tgt.pos:
                    take = min(tgt.waste_level, t.capacity - t.load)
                    tgt.waste_level -= take; t.load += take; collected += take
                    if take < WASTED_BELOW:
                        unnecessary += 1
                    ev.append(f"Truck {t.uid} collecting at Bin {tgt.unique_id}: +{take} waste ({t.load}/{t.capacity})"
                              + (" - bin was almost empty" if take < WASTED_BELOW else "")
                              + f" [distance {t.travel} cells, time {step - t.t0} steps]")
                    t.state = "collecting"
            elif t.state == "collecting":
                t.idx = (t.idx + 1) % len(t.route)
                if t.load >= DUMP_AT * t.capacity:
                    t.state = "to_landfill"
                    ev.append(f"Truck {t.uid} is FULL ({t.load}/{t.capacity}) -> heading to the landfill")
                else:
                    t.state = "to_bin"; t.travel, t.t0 = 0, step
            elif t.state == "to_landfill":
                if t.pos != lf:
                    t.pos = m.find_road_path(t.pos, lf)[0]
                if t.pos == lf:
                    t.state = "dumping"
            elif t.state == "dumping":
                dumped += t.load
                ev.append(f"Truck {t.uid} dumped {t.load} waste at the landfill")
                t.load = 0; t.state = "to_bin"; t.travel, t.t0 = 0, step
        if ev:
            sc["e"][step] = ev
        sc["f"].append(snap())
    return sc


if __name__ == "__main__":
    b = run_baseline(12, 4, 42, 240)
    print("collected", b["f"][-1][3], "dumped", b["f"][-1][4], "avg full", sum(f[5] for f in b["f"]) / len(b["f"]), "unnecessary", b["f"][-1][6])
