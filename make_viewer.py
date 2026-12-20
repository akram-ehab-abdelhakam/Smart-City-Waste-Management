"""Builds Simulation.html: a self-contained 3D viewer of the real Mesa model.

Usage:  python make_viewer.py
Then double-click Simulation.html (no install, no internet needed).

For every combination of bins and trucks it runs two systems on the SAME city and the SAME bins:
  - smart : the multi-agent system (Contract Net Protocol), the real Mesa model
  - base  : traditional fixed routes (baseline.py)
and two fill patterns: "even" (every bin fills at 2 units per step, the model default) and
"uneven" (bins fill at different speeds, closer to a real city).
"""
import json, random, sys
from model import WasteManagementModel
from baseline import WASTED_BELOW, run_baseline

STEPS = 240
SEED = 42
BINS = [6, 9, 12, 15]
TRUCKS = [2, 3, 4, 5, 6, 8]
PATTERNS = ["even", "uneven"]
STATES = ["idle", "to_bin", "collecting", "to_landfill", "queued", "dumping"]


def rates_for(pattern, n_bins, seed=SEED):
    if pattern == "even":
        return None
    r = random.Random(seed * 7 + n_bins)
    return [r.choice([1, 1, 2, 3, 4, 6]) for _ in range(n_bins)]


def scenario(n_bins, n_trucks, pattern="even", seed=SEED, steps=STEPS, **settings):
    """Run the smart system and keep one snapshot per step.

    ``settings`` goes to the model (threshold, truck_capacity, wait_weight).
    """
    m = WasteManagementModel(n_bins=n_bins, n_trucks=n_trucks, seed=seed, **settings)
    rates = rates_for(pattern, n_bins, seed)
    if rates:
        for b, r in zip(m.bins, rates):
            b.generation_rate = r
    unnecessary = 0

    def snap():
        trucks = []
        for t in m.trucks:
            trucks += [t.pos[0], t.pos[1], STATES.index(t.state), t.load]
        full = sum(1 for b in m.bins if b.is_full)
        return [[b.waste_level for b in m.bins], trucks, m.landfill.queue_length,
                m.waste_collected, m.waste_dumped, full, unnecessary, m.waste_overflow,
                sum(1 for b in m.bins if b.needs_truck)]

    sc = {"bins": [[b.unique_id, b.pos[0], b.pos[1], b.generation_rate] for b in m.bins],
          "trucks": [t.unique_id for t in m.trucks], "landfill": list(m.landfill.pos),
          "lid": m.landfill.unique_id,
          # f: one snapshot per step, e: human log lines, w: winning bids,
          # m: the protocol messages, p: every pickup with its trip
          "f": [snap()], "w": {}, "e": {}, "m": {}, "p": {}}

    # The trip of every truck and the list of messages are only needed by the
    # page, so they are derived here from the model's events, not in the model.
    legs: dict[int, dict] = {}     # truck id -> current trip to a bin

    def pickups_of_step(step: int) -> list[list[int]]:
        """[truck, bin, cells driven, steps spent, waste taken] for this step."""
        for t in m.trucks:                               # 1. cells driven
            leg = legs.setdefault(t.unique_id,
                                  {"target": None, "start": step, "cells": 0, "pos": t.pos})
            leg["cells"] += abs(t.pos[0] - leg["pos"][0]) + abs(t.pos[1] - leg["pos"][1])
            leg["pos"] = t.pos
        out = []
        for e in m.events:                               # 2. trips that ended
            if e["type"] == "collect":
                leg = legs[e["truck"]]
                out.append([e["truck"], e["bin"], leg["cells"], step - leg["start"],
                            e["amount"]])
                leg["target"] = None
        for t in m.trucks:                               # 3. trips that start now
            leg = legs[t.unique_id]
            target = t.target_bin.unique_id if t.target_bin else None
            if target is not None and target != leg["target"]:
                leg.update(target=target, start=step, cells=0)
        return out

    def messages_of_step(step: int) -> list[list]:
        """The Contract Net traffic of this step, as [performative, sender, receiver, text]."""
        rows: list[list] = []
        for e in m.events:
            kind = e.get("type")
            if kind == "cfp":
                rows.append([0, e["bin"], -1, f"needs a truck ({e['level']}/100)"])
                for b in e.get("bids", []):
                    rows.append([1, b["truck"], e["bin"], f"cost {b['cost']:.1f}"])
                for d in e.get("declined", []):
                    rows.append([3, d["truck"], e["bin"], d["reason"]])
                if e.get("winner"):
                    cost = next((b["cost"] for b in e.get("bids", [])
                                 if b["truck"] == e["winner"]), 0.0)
                    rows.append([2, e["bin"], e["winner"], f"awards the job (cost {cost:.1f})"])
                    rows += [[5, e["bin"], b["truck"], "another truck was cheaper"]
                             for b in e["bids"] if b["truck"] != e["winner"]]
            elif kind == "queue":
                rows.append([0, e["truck"], m.landfill.unique_id, "requests to dump"])
            elif kind == "dump":
                rows.append([2, m.landfill.unique_id, e["truck"],
                             f"may dump {e['amount']} waste"])
        for entry in m.log_entries:                      # human event lines
            rows.append([4, -1, -1, entry["text"]])
        return rows

    for step in range(1, steps + 1):
        m.step()
        unnecessary += sum(1 for e in m.events
                           if e["type"] == "collect" and e["amount"] < WASTED_BELOW)
        sc["f"].append(snap())
        lines = [str(x) for x in m.messages]
        if lines:
            sc["e"][step] = lines
        # w: [bin, winning truck, cost, [[truck, cost] of the losers]]
        wins = [[e["bin"], e["winner"],
                 next(b["cost"] for b in e["bids"] if b["truck"] == e["winner"]),
                 [[b["truck"], b["cost"]] for b in e["bids"] if b["truck"] != e["winner"]]]
                for e in m.events if e["type"] == "cfp" and e["winner"]]
        if wins:
            sc["w"][step] = wins
        rows = messages_of_step(step)
        if rows:
            sc["m"][step] = rows
        new_pickups = pickups_of_step(step)
        if new_pickups:
            sc["p"][step] = new_pickups
    return sc


def main(out="Simulation.html"):
    data = {"grid": 20, "spacing": 5, "binsOpts": BINS, "trucksOpts": TRUCKS, "patterns": PATTERNS,
            "defBins": 12, "defTrucks": 4, "sc": {}}
    # The message log of the protocol is big, so it is only stored for the two
    # scenarios the page opens by default (12 bins / 4 trucks, both fill
    # patterns). The other combinations keep the plain event log.
    keep_messages = {f"{pat}_{data['defBins']}_{data['defTrucks']}" for pat in PATTERNS}
    for pat in PATTERNS:
        for b in BINS:
            for t in TRUCKS:
                key = f"{pat}_{b}_{t}"
                smart = scenario(b, t, pat)
                if key not in keep_messages:
                    smart.pop("m", None)      # no message log for this one
                data["sc"][key] = {
                    "s": smart,
                    "b": run_baseline(b, t, SEED, STEPS, rates_for(pat, b))}
    three = open("three.min.js", encoding="utf-8").read()
    html = open("viewer_template.html", encoding="utf-8").read()
    html = html.replace("/*__THREE__*/", three).replace("__DATA__", json.dumps(data, separators=(",", ":")))
    open(out, "w", encoding="utf-8").write(html)
    print(f"wrote {out} ({len(html)/1e6:.1f} MB)")


if __name__ == "__main__":
    main(*sys.argv[1:])
