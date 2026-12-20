"""
server.py
=========
Live API for the Smart City Waste Management simulation.

It runs the *real* Mesa model (model.py / agents.py) in a background thread and
exposes it over HTTP so ``city_simulation.html`` can draw it in the browser.
The page contains no simulation logic: every
position, bin level, auction, statistic and log line comes from this server.

Only the Python standard library is used besides Mesa itself.

Endpoints
---------
GET  /                  the web page (city_simulation.html)
GET  /api/init          static city (roads, buildings, plants) + full state
GET  /api/state         current state (one JSON document)
GET  /api/stream        Server-Sent Events: ``init`` once, then ``tick`` /
                        ``status`` events as the simulation advances
POST /api/control       {"action": "play" | "pause" | "toggle" | "step" |
                                    "reset" | "newcity" | "speed" | "params",
                         "speed": 2, "bins": 10, "trucks": 6,
                         "capacity": 300, "seed": 7}
GET  /api/health        small liveness probe

Run
---
    python server.py                 # opens Chrome on http://127.0.0.1:8000
    python server.py --port 9000 --bins 12 --trucks 5 --seed 3 --no-browser
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import random
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import mesa

from model import WasteManagementModel

HERE = Path(__file__).resolve().parent
TICK_MS = 650            # wall-clock length of one tick at 1x speed
SPEEDS = (0.5, 1, 2, 4, 8)
CAPACITIES = (100, 200, 300)   # truck sizes offered by the page
HISTORY_MAX = 1500


# ---------------------------------------------------------------------------
# The live simulation, shared by every connected browser
# ---------------------------------------------------------------------------
class LiveSimulation:
    """Owns the Mesa model, the play/pause state and the tick thread."""

    def __init__(self, bins: int, trucks: int, seed: int, capacity: int = 100) -> None:
        self.lock = threading.RLock()
        self.params = {"bins": bins, "trucks": trucks, "seed": seed,
                       "capacity": capacity}
        self.speed = 1.0
        self.running = False
        self.started = False
        self.version = 0                       # bumps on every rebuild
        self.clients: set[queue.Queue] = set()
        self.history: list[dict] = []
        self.model: WasteManagementModel
        self.ticks_served = 0
        self._build()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="mesa-ticker")
        self._thread.start()

    # -- model lifecycle ------------------------------------------------------
    def _build(self) -> None:
        p = self.params
        self.model = WasteManagementModel(
            n_bins=p["bins"], n_trucks=p["trucks"], seed=p["seed"],
            truck_capacity=p["capacity"])
        self.history = []
        self.version += 1
        self._record_history()

    def _record_history(self) -> None:
        m = self.model
        n = len(m.bins) or 1
        cap = sum(t.capacity for t in m.trucks) or 1
        self.history.append({
            "t": m._steps,
            "collected": m.waste_collected,
            "dumped": m.waste_dumped,
            "recycled": m.waste_recycled,
            "avgFill": 100 * sum(b.waste_level / b.capacity for b in m.bins) / n,
            "full": 100 * sum(1 for b in m.bins if b.is_full) / n,
            "load": 100 * sum(t.load for t in m.trucks) / cap,
        })
        if len(self.history) > HISTORY_MAX:
            del self.history[1:301]

    # -- serialisation --------------------------------------------------------
    def static_city(self) -> dict:
        m = self.model
        return {
            "width": m.width, "height": m.height, "spacing": m.road_spacing,
            "roadX": sorted(m.road_x), "roadY": sorted(m.road_y),
            "buildings": m.buildings,
            "plants": [{"id": r.uid, "pos": list(r.pos), "size": r.size} for r in m.recycling_centers],
            "landfillId": m.landfill.unique_id,
        }

    def dynamic(self) -> dict:
        m = self.model
        lf = m.landfill
        return {
            "tick": m._steps,
            "bins": [{
                "id": b.unique_id, "pos": list(b.pos), "level": b.waste_level,
                "cap": b.capacity, "threshold": b.threshold,
                "assigned": b.assigned_truck.unique_id if b.assigned_truck else None,
            } for b in m.bins],
            "trucks": [{
                "id": t.unique_id, "pos": list(t.pos), "state": t.state,
                "load": t.load, "cap": t.capacity,
                "target": t.target_bin.unique_id if t.target_bin else None,
                "lastBid": t.last_bid,
                "route": [list(c) for c in t.route],
            } for t in m.trucks],
            "landfill": {"id": lf.unique_id, "pos": list(lf.pos),
                         "queue": [t.unique_id for t in lf.queue],
                         "served": lf.processed_trucks, "received": lf.total_waste_received},
            "plants": [{"id": r.uid, "processed": r.processed} for r in m.recycling_centers],
            "stats": {"collected": m.waste_collected, "dumped": m.waste_dumped,
                      "recycled": m.waste_recycled, "contracts": m.contracts_awarded,
                      "overflow": m.waste_overflow},
            "lastAuction": m.last_auction,
            # bins whose call is still open, the longest waiting first
            "waiting": sorted(({"id": b.unique_id, "wait": b.waiting_time}
                               for b in m.bins if b.needs_truck),
                              key=lambda w: -w["wait"]),
        }

    def status(self) -> dict:
        return {
            "running": self.running, "started": self.started, "speed": self.speed,
            "tickMs": TICK_MS, "params": dict(self.params), "version": self.version,
            "backend": f"Mesa {mesa.__version__}",
        }

    def init_payload(self) -> dict:
        with self.lock:
            return {"city": self.static_city(), "state": self.dynamic(),
                    "history": list(self.history), "status": self.status(),
                    "log": []}

    # -- broadcasting ---------------------------------------------------------
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self.lock:
            self.clients.add(q)
            q.put(("init", self.init_payload()))
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.lock:
            self.clients.discard(q)

    def _broadcast(self, event: str, payload: dict) -> None:
        dead = []
        for q in list(self.clients):
            try:
                q.put_nowait((event, payload))
            except queue.Full:
                dead.append(q)           # a stuck client is dropped, not waited on
        for q in dead:
            self.clients.discard(q)

    # -- stepping -------------------------------------------------------------
    def _do_step(self) -> None:
        """Advance the Mesa model by one tick and publish the result."""
        m = self.model
        m.step()
        self.ticks_served += 1
        self._record_history()
        payload = self.dynamic()
        payload["events"] = list(m.events)
        payload["log"] = list(m.log_entries)
        payload["history"] = self.history[-1]
        payload["version"] = self.version
        payload["status"] = self.status()
        self._broadcast("tick", payload)

    def _loop(self) -> None:
        next_due = time.monotonic()
        while not self._stop.is_set():
            with self.lock:
                running, speed = self.running, self.speed
            if not running:
                next_due = time.monotonic() + 0.05
                time.sleep(0.03)
                continue
            interval = TICK_MS / 1000.0 / speed
            now = time.monotonic()
            if now < next_due:
                time.sleep(min(0.02, next_due - now))
                continue
            with self.lock:
                if self.running:
                    self._do_step()
            # keep a steady cadence without spiralling if a tick ran long
            next_due = max(next_due + interval, time.monotonic() - interval)

    # -- control --------------------------------------------------------------
    def control(self, body: dict) -> dict:
        action = str(body.get("action", ""))
        with self.lock:
            if action == "play":
                self.running = True
                self.started = True
            elif action == "pause":
                self.running = False
            elif action == "toggle":
                self.running = not self.running
                self.started = True
            elif action == "step":
                self.running = False
                self.started = True
                self._do_step()
            elif action == "speed":
                s = float(body.get("speed", 1))
                self.speed = min(SPEEDS, key=lambda v: abs(v - s))
            elif action in ("reset", "newcity", "params"):
                if "bins" in body:
                    self.params["bins"] = max(1, min(20, int(body["bins"])))
                if "trucks" in body:
                    self.params["trucks"] = max(1, min(10, int(body["trucks"])))
                if "capacity" in body:
                    wanted = int(body["capacity"])
                    self.params["capacity"] = min(CAPACITIES, key=lambda c: abs(c - wanted))
                if action == "newcity":
                    self.params["seed"] = int(body.get("seed") or random.randint(1, 99999))
                elif "seed" in body:
                    self.params["seed"] = int(body["seed"])
                keep = bool(body.get("keepRunning", action != "reset"))
                self._build()
                if not keep:
                    self.running = False
                    self.started = False
                self._broadcast("init", self.init_payload())
                return self.status()
            else:
                raise ValueError(f"unknown action {action!r}")
            st = self.status()
            self._broadcast("status", st)
            return st


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------
SIM: LiveSimulation
HTML_PATH: Path


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "SmartCityMesa/1.0"

    def log_message(self, fmt, *args):             # keep the console quiet
        if os.environ.get("SIM_VERBOSE"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"))

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html", "/city_simulation.html"):
            self._send(200, HTML_PATH.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/health":
            self._json({"ok": True, "backend": f"Mesa {mesa.__version__}", "tick": SIM.model._steps})
        elif path == "/api/init":
            self._json(SIM.init_payload())
        elif path == "/api/state":
            with SIM.lock:
                st = SIM.dynamic()
                st["status"] = SIM.status()
            self._json(st)
        elif path == "/api/stream":
            self._stream()
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if urlparse(self.path).path != "/api/control":
            self._json({"error": "not found"}, 404)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            self._json({"ok": True, "status": SIM.control(body)})
        except (ValueError, TypeError, KeyError) as exc:
            self._json({"ok": False, "error": str(exc)}, 400)

    def _stream(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self._cors()
        self.end_headers()
        q = SIM.subscribe()
        try:
            while True:
                try:
                    event, payload = q.get(timeout=10)
                    msg = f"event: {event}\ndata: {json.dumps(payload)}\n\n"
                except queue.Empty:
                    msg = ": keep-alive\n\n"
                self.wfile.write(msg.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            SIM.unsubscribe(q)
            self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def open_chrome(url: str) -> None:
    """Open the page in Chrome when it can be found, else the default browser."""
    candidates = [
        os.environ.get("CHROME_PATH", ""),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome") or "", shutil.which("chrome") or "",
        shutil.which("chromium") or "",
    ]
    for exe in candidates:
        if exe and os.path.exists(exe):
            try:
                subprocess.Popen([exe, url])
                return
            except OSError:
                continue
    webbrowser.open(url)


def main() -> None:
    global SIM, HTML_PATH
    ap = argparse.ArgumentParser(description="Live Mesa API + web UI for the smart-city waste simulation")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--bins", type=int, default=10)
    ap.add_argument("--trucks", type=int, default=6)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--capacity", type=int, default=100, choices=CAPACITIES,
                    help="truck capacity in units (a bin holds 100)")
    ap.add_argument("--html", default=str(HERE / "city_simulation.html"))
    ap.add_argument("--no-browser", action="store_true", help="do not open Chrome")
    args = ap.parse_args()

    HTML_PATH = Path(args.html)
    if not HTML_PATH.exists():
        sys.exit(f"HTML file not found: {HTML_PATH}")
    SIM = LiveSimulation(max(1, min(20, args.bins)), max(1, min(10, args.trucks)),
                         args.seed, args.capacity)
    httpd = Server((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"Smart City Waste Management - live Mesa {mesa.__version__} backend")
    print(f"  page : {url}")
    print(f"  API  : {url}api/state   {url}api/stream (SSE)   POST {url}api/control")
    print("  Ctrl+C to stop")
    if not args.no_browser:
        threading.Timer(0.8, open_chrome, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
