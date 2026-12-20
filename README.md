# Smart City Waste Management — Multi-Agent System (MAS)

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Mesa](https://img.shields.io/badge/Framework-Mesa%202.x-2E7D32)
![Protocol](https://img.shields.io/badge/Protocol-FIPA%20Contract%20Net-1565C0)
![Architecture](https://img.shields.io/badge/Architecture-Decentralized%20MAS-6A1B9A)

A decentralized **Multi-Agent System (MAS)** simulation for urban waste collection built with **Python** and **Mesa**. Instead of following rigid schedules and fixed routes—which waste fuel on nearly empty bins while leaving busy areas overflowing—autonomous smart bins, collection trucks, and a landfill coordinate dynamically using the **FIPA Contract Net Protocol (CNP)** with **zero central controller**.

---

## Table of Contents
- [Problem & Motivation](#problem--motivation)
- [System Architecture](#system-architecture)
- [Autonomous Agents & Social Laws](#autonomous-agents--social-laws)
- [Negotiation & Decision Formulas](#negotiation--decision-formulas)
- [Truck State Machine](#truck-state-machine)
- [Key Highlights & Results](#key-highlights--results)
- [Installation & Usage](#installation--usage)
- [Live Web API](#live-web-api)
- [Project Structure](#project-structure)
- [Contributors](#contributors)

---

## Problem & Motivation

Traditional municipal waste collection relies on static routes and fixed calendars:
- **Wasted Visits & Fuel:** Trucks visit bins that are barely filled.
- **Street Overflow:** High-demand bins fill up early and spill waste before the scheduled tour arrives.
- **Lack of Adaptability:** Static schedules cannot react to uneven waste generation across neighborhoods.

**Our Solution:** Every physical entity in the city is modeled as an autonomous software agent. Collection is triggered strictly by real demand, tasks are allocated through decentralized auctions, distant bins are protected against starvation via waiting-time utility weighting, and shared landfill access is governed by social laws.

---

## System Architecture

The `WasteManagementModel` provides the `20 x 20` city environment (`MultiGrid`), road network (streets every 5th row and column with **Breadth-First Search** routing so trucks never cut across city blocks), `RandomActivation` scheduler, and `DataCollector`. **All operational decisions are made strictly by the agents.**

```mermaid
flowchart LR
    subgraph Env["WasteManagementModel (20x20 City Grid, BFS Road Network, RandomActivation)"]
        B["SmartBinAgent<br/>(Proactive Manager)"]
        T["TruckAgent<br/>(Utility-Based Contractor)"]
        L["LandfillAgent<br/>(Reactive Coordinator)"]
        R["Recycling Plants<br/>(35% Waste Diverted)"]

        B -- "cfp / accept / reject" --> T
        T -- "proposal (bid) / inform-done" --> B
        T -- "request to dump" --> L
        L -- "FIFO service (1 truck/step)" --> T
        L -. "diverts 35%" .-> R
    end
```

---

## Autonomous Agents & Social Laws

| Agent | MAS Paradigm | Internal State | Autonomous Behavior |
| :--- | :--- | :--- | :--- |
| **`SmartBinAgent`** | **Proactive** (CNP Manager) | Capacity (`100`), fill level, generation rate (`+2/step`), threshold (`80%`), waiting time, overflow | Monitors its own waste level. At `>= 80%` (if unassigned), broadcasts a Call for Proposals (`cfp`), awards the contract to the **lowest bid**, and rejects all other bidders. |
| **`TruckAgent`** | **Utility-Based** (CNP Contractor) | Capacity (`100` / `200` / `300`), current load, state, target bin, cached BFS road route | Evaluates all open CFPs it has room to empty completely, bids on the single call that maximizes its **utility**, drives along the road network, collects waste, and heads to the landfill when unable to fit another full bin. |
| **`LandfillAgent`** | **Reactive Coordinator** | FIFO queue (`deque`), service state, processed trucks, total waste received | Enforces orderly unloading over a shared resource: serves **one truck per step** in arrival order (**FIFO**), resets truck load to `0`, and diverts `35%` of dumped waste to the nearest recycling plant. |

### Enforced Social Laws
1. **Single-Task Commitment:** A busy truck (`state != idle`) never bids on a second task, preventing route oscillation.
2. **Full-Pickup Guarantee:** A truck only bids if its remaining capacity can empty the entire bin in one pickup (`free_capacity >= bin.waste_level`).
3. **Conflict-Free Unloading:** Trucks enqueue upon reaching the landfill and unload strictly one per tick in FIFO order.

---

## Negotiation & Decision Formulas

Task allocation uses a **two-sided decision mechanism** following the FIPA Contract Net Protocol. Within a single simulation tick, negotiation runs in iterative rounds so a truck whose bid is rejected can immediately bid on another open bin in the same step.

```mermaid
sequenceDiagram
    participant Bin as SmartBinAgent (Manager)
    participant Trucks as TruckAgents (Contractors)
    participant Dump as LandfillAgent (Coordinator)

    Bin->>Trucks: 1. cfp (fill >= 80% & unassigned)
    Note over Trucks: Idle trucks with sufficient capacity<br/>select call with max(utility)
    Trucks->>Bin: 2. proposal (bid = distance + load penalty)
    Bin->>Trucks: 3. accept-proposal (lowest bidder wins)
    Bin->>Trucks: 4. reject-proposal (losers free to bid again same tick)
    Note over Trucks: 5. Winner follows BFS road path & empties bin
    Trucks->>Bin: 6. inform-done (contract complete)
    Trucks->>Dump: 7. enqueue (when remaining space < 1 full bin)
    Dump->>Trucks: 8. FIFO service (1 truck/tick, load = 0 -> idle)
```

### 1. Bin's Question — *"Which truck is cheapest?"* (Bid Cost, Lowest Wins)

```text
bid = manhattan_distance(truck, bin) + (load / capacity) * 20
```

- Both terms are normalized in **grid cells** (`20` is the maximum grid dimension), ensuring neither distance nor current truck load dominates the cost.
- With default `100`-unit trucks, one bin (`>= 80` units) fills a truck so bids occur empty (`penalty = 0`). With larger `200`- or `300`-unit trucks, `64%–70%` of bids carry an active load penalty, allowing lighter trucks slightly farther away to outbid heavily loaded nearby trucks.

### 2. Truck's Question — *"Which open call is most worth answering?"* (Utility, Highest Wins)

```text
utility = 0.5 * waiting_time(bin) - bid
```

- **Anti-Starvation Fairness:** A truck is willing to drive **0.5 extra cells** for every step a bin has been waiting unanswered.
- Tuned across 30 independent validation seeds, `wait_weight = 0.5` cuts maximum bin waiting time by more than half (**from `119.4` steps down to `52.4` steps**) at a throughput cost of only `2.8%`.

---

## Truck State Machine

```mermaid
stateDiagram-v2
    [*] --> idle
    idle --> to_bin : proposal accepted (compute BFS route)
    to_bin --> idle : collected & has room for another bin (200/300 cap)
    to_bin --> to_landfill : collected & free_capacity < min_bin_waste
    idle --> to_landfill : open calls exist, none fit, load > 0
    to_landfill --> queued : arrived at landfill (join FIFO queue)
    queued --> idle : served by landfill (load = 0)
```

---

## Key Highlights & Results

Evaluated against a **Traditional Fixed-Route Baseline** (nearest-neighbor tour across the exact same seeded cities, bin locations, fleet sizes, and even/uneven fill patterns over 10 setups x 10 random seeds):

| Metric | Smart MAS vs. Fixed Routes | Outcome |
| :--- | :--- | :--- |
| **Total Distance Driven** | **3.7% – 13.7% less** driving | Smart wins in **10 / 10** setups |
| **Collection Efficiency (Waste / Cell)** | **1.1% – 18.9% more** waste per cell | Smart wins in **10 / 10** setups |
| **Longest Full-Bin Wait** | **4 – 13 steps shorter** | Smart wins in **10 / 10** setups |
| **Wasted Visits (< 50 units)** | **0.0** vs. `2.7 – 57.4` wasted trips | Smart wins in **10 / 10** setups |
| **Street Overflow** | Up to **19% lower** overflow | Smart wins in **8 / 10** setups |

> Lowering the bin calling threshold from `80%` to `60%` further reduces average full bins below fixed routes in **5 of 6** tested setups while still driving fewer cells overall.

### Visual Benchmark Charts

#### Smart MAS vs. Traditional Fixed Routes (Uneven Filling, 10 Seeds)
![Smart vs Traditional Fixed Routes](results/compare.png)

#### Fairness vs. Throughput — Waiting-Time Weight Tuning (`0.5` Chosen)
![Waiting Time Weight Sweep](results/wait_weight.png)

#### Fleet & City Scaling Sweeps
![Fleet and Bin Sweeps](results/sweeps.png)

#### Typical Single Run (`12` Bins, `4` Trucks, `200` Steps)
![Typical Simulation Run](results/typical_run.png)

---

## Installation & Usage

### Prerequisites
- **Python 3.10+**

```bash
git clone https://github.com/akram-ehab-abdelhakam/Smart-City-Waste-Management.git
cd Smart-City-Waste-Management
pip install -r requirements.txt
```

### 1. Zero-Install 3D Side-by-Side Viewer (`Simulation.html`)
Double-click **`Simulation.html`** in any modern browser — **no Python installation and no internet connection required**. Replays verified 3D WebGL runs (`three.js`) comparing the Smart Multi-Agent System side-by-side against Traditional Fixed Routes across multiple fleet sizes and fill patterns.

### 2. Live Web Control Room (Recommended)
Runs the real Mesa model in a background thread and streams live state, auctions, routes, KPIs, and charts to the browser over **Server-Sent Events (SSE)** using only the Python standard library:

```bash
python server.py
# Or on Windows, double-click: run_html.bat
```

Opens automatically at `http://127.0.0.1:8000/`. Customize parameters via CLI or live UI controls:

```bash
python server.py --bins 12 --trucks 5 --capacity 300 --seed 3 --port 9000 --no-browser
```

### 3. Step-by-Step Console Simulation
Prints human-readable negotiation rounds, pickups, and landfill queue operations:

```bash
python run.py --steps 200 --bins 6 --trucks 3 --seed 42
```

### 4. Reproduce All Benchmarks & Integrity Checks
```bash
python compare.py          # Smart MAS vs. fixed routes across 10 setups x 10 seeds
python experiments.py      # Fleet size, bin count, wait weight, threshold & capacity sweeps
python typical_run.py      # Single-run trajectory and queue analysis
python make_viewer.py      # Rebuild self-contained 3D Simulation.html
python verify_numbers.py   # Bit-exact check of Simulation.html against fresh Mesa runs
```

### 5. Solara Interactive Dashboard (Optional)
```bash
python -m solara run app.py
```

---

## Live Web API

`server.py` exposes a lightweight JSON + SSE interface:
- `GET /` — Interactive browser control room (`city_simulation.html`)
- `GET /api/init` — Static city layout (roads, blocks, recycling plants) + initial state
- `GET /api/state` — Current tick snapshot (bins, trucks, routes, auction bids, stats)
- `GET /api/stream` — Real-time **Server-Sent Events** stream (`init`, `tick`, `status`)
- `POST /api/control` — Runtime controls (`play`, `pause`, `toggle`, `step`, `reset`, `newcity`, `speed`, `params`)

---

## Project Structure

| File | Description |
| :--- | :--- |
| `agents.py` | `SmartBinAgent`, `TruckAgent`, and `LandfillAgent` with FIPA CNP negotiation & FIFO social laws |
| `model.py` | `WasteManagementModel`: `20x20` `MultiGrid`, road network, BFS routing, negotiation loop, `DataCollector` |
| `baseline.py` | Traditional fixed-route nearest-neighbor baseline on identical seeded cities |
| `compare.py` | Multi-seed benchmark comparing Smart MAS against Traditional Fixed Routes (`results/compare.*`) |
| `experiments.py` | Parameter sweeps for fleet size, bin density, waiting-time weight, threshold, and truck capacity |
| `typical_run.py` | Generates single-run cumulative waste, full-bin, and landfill-queue charts |
| `server.py` | Zero-dependency multithreaded HTTP + SSE live backend for the web UI |
| `city_simulation.html` | Real-time interactive HTML5 Canvas control room (map, live auction breakdown, fleet & charts) |
| `Simulation.html` | Self-contained offline 3D WebGL viewer comparing Smart MAS and Fixed Routes side-by-side |
| `make_viewer.py`, `viewer_template.html`, `three.min.js` | Builder pipeline for `Simulation.html` |
| `verify_numbers.py` | Automated verification confirming `Simulation.html` matches live Mesa runs bit-for-bit |
| `run_html.bat` | One-click Windows launcher for the live browser simulation |
| `run.py` | Headless CLI runner with formatted event logging and summary statistics |
| `app.py` | Alternative Solara + Matplotlib dashboard |
| `results/` | Generated CSV benchmark tables and Matplotlib figures |

---

## Contributors

Developed for **Agent-Based Systems (AI314)**:

- **Akram Ehab Abdelhakam** — [@akram-ehab-abdelhakam](https://github.com/akram-ehab-abdelhakam)
- **Soliman Waleed**
- **Youssef Saeed**
