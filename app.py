"""
app.py
======
Task 7 - Solara Visualization (control-room edition)

Browser front-end for the Smart City Waste Management simulation:

* a 2D city map with roads, buildings, recycling plants, the landfill,
  smart bins with live fill gauges and trucks that drive along the streets,
* smooth truck motion (each tick is drawn as several sub-frames),
* live KPI tiles, history charts and an agent-message log,
* Start / Pause / Resume / Step / Reset buttons and a speed slider.

Why this file does not use ``JupyterViz`` directly
--------------------------------------------------
Mesa 2.4 ships its Solara integration as ``mesa.experimental.jupyter_viz``,
whose ipyvuetify cards do not render with the installed Solara version.
This module therefore builds the page from native Solara components and
draws the map with matplotlib (``solara.FigureMatplotlib``), exactly the
stack Mesa's own SolaraViz uses in Mesa 3.x.

Run it with::

    python -m solara run app.py

Then open http://localhost:8765 in the browser.
"""

import io
import math
import threading
import time

import numpy as np

from matplotlib import font_manager
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Circle, FancyBboxPatch, Polygon, Rectangle, Wedge

from PIL import Image, ImageDraw, ImageFont

import solara

from agents import LandfillAgent, SmartBinAgent, TruckAgent
from model import WasteManagementModel


# Fixed world size (as requested).
WIDTH = 20
HEIGHT = 20

# Wall-clock length of one simulation tick at 1x speed (seconds) and the
# animation frame rate. Each tick is split into several sub-frames so trucks glide.
TICK_SECONDS = 0.9
TARGET_FPS = 12      # animation frames per second the loop aims for
MAX_SUBFRAMES = 8    # never split a tick into more than this many frames


# The play loop steps the model in a background thread while Solara draws
# from the main thread. This lock makes sure a frame is never drawn while
# the model is half-way through a tick (that race caused a KeyError).
_LOCK = threading.RLock()


def _locked(func):
    def wrapper(*args, **kwargs):
        with _LOCK:
            return func(*args, **kwargs)

    wrapper.__name__ = func.__name__
    wrapper.__doc__ = func.__doc__
    return wrapper


# ----------------------------------------------------------------------
# Palette
# ----------------------------------------------------------------------
BG = "#0a1220"
ROAD = "#151e30"
BLOCK = "#1c2a45"
INK = "#e7eef9"
MUTED = "#8497b6"

TRUCK_COLORS = {
    TruckAgent.IDLE: "#4aa3ff",
    TruckAgent.TO_BIN: "#ffa43a",
    TruckAgent.COLLECTING: "#fdd835",
    TruckAgent.TO_LANDFILL: "#a98bff",
    TruckAgent.QUEUED: "#8a96ad",
    TruckAgent.DUMPING: "#ab47bc",
}
TRUCK_LABELS = {
    TruckAgent.IDLE: "Idle",
    TruckAgent.TO_BIN: "To bin",
    TruckAgent.TO_LANDFILL: "To landfill",
    TruckAgent.QUEUED: "Queued",
    TruckAgent.COLLECTING: "Collecting",
    TruckAgent.DUMPING: "Dumping",
}
BUILDING_COLORS = {
    "house": ["#c4685a", "#bd8a52", "#6f93b8", "#8f7fbd"],
    "apartment": ["#5a7cae"],
    "office": ["#3f83a8"],
    "shop": ["#8b6a45"],
}


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _mix(c1: str, c2: str, t: float) -> str:
    """Blend two ``#rrggbb`` colours."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(_lerp(x, y, t)):02x}" for x, y in zip(a, b))


def bin_color(ratio: float) -> str:
    """Green -> amber -> red as a bin fills up."""
    if ratio < 0.5:
        return _mix("#34d399", "#fbbf24", ratio / 0.5)
    if ratio < 0.8:
        return _mix("#fbbf24", "#ff5d6c", (ratio - 0.5) / 0.3)
    return "#ff4457"


# ----------------------------------------------------------------------
# Agent portrayal (kept from the original design; also used by tooltips)
# ----------------------------------------------------------------------
def agent_portrayal(agent) -> dict:
    """Map an agent to its visual representation."""
    if isinstance(agent, SmartBinAgent):
        return {
            "shape": "circle",
            "color": bin_color(agent.fill_ratio),
            "status": "full" if agent.is_full else "ok",
            "label": f"Bin {agent.unique_id} ({agent.waste_level}/{agent.capacity})",
        }
    if isinstance(agent, TruckAgent):
        return {
            "shape": "rect",
            "color": TRUCK_COLORS.get(agent.state, "#424242"),
            "status": agent.state,
            "label": f"Truck {agent.unique_id} ({agent.state}, {agent.load}/{agent.capacity})",
        }
    if isinstance(agent, LandfillAgent):
        return {
            "shape": "square",
            "color": "#5d4037",
            "status": "landfill",
            "label": f"Landfill (queue: {agent.queue_length})",
        }
    return {"shape": "circle", "color": "#9e9e9e"}


# ----------------------------------------------------------------------
# City map drawing
# ----------------------------------------------------------------------
def _new_axes(model):
    """A square figure whose axes fill it completely (1 cell = fixed pixels)."""
    fig = Figure(figsize=(7.2, 7.2), dpi=100, facecolor=BG)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_facecolor(BG)
    ax.set_xlim(-0.5, model.width - 0.5)
    ax.set_ylim(-0.5, model.height - 0.5)
    ax.set_aspect("equal")
    ax.axis("off")
    return fig, ax


# The roads, blocks, buildings and plant/landfill bases never change, so
# they are rendered once per model and reused as a background image. This
# makes every animation frame ~10x cheaper (the main cause of a "frozen"
# looking simulation was redrawing ~800 shapes on every frame).
_STATIC_CACHE: dict = {}


@_locked
def _static_layer(model):
    key = id(model)
    if key not in _STATIC_CACHE:
        _STATIC_CACHE.clear()
        fig, ax = _new_axes(model)
        w, h = model.width, model.height
        # --- roads ----------------------------------------------------------
        for ry in model.road_y:
            ax.add_patch(Rectangle((-0.5, ry - 0.5), w, 1, color=ROAD, zorder=1, lw=0))
        for rx in model.road_x:
            ax.add_patch(Rectangle((rx - 0.5, -0.5), 1, h, color=ROAD, zorder=1, lw=0))
        for ry in model.road_y:
            ax.plot([-0.5, w - 0.5], [ry, ry], color="#3a4866", lw=0.8, ls=(0, (4, 5)), zorder=2)
        for rx in model.road_x:
            ax.plot([rx, rx], [-0.5, h - 0.5], color="#3a4866", lw=0.8, ls=(0, (4, 5)), zorder=2)

        # --- city blocks ----------------------------------------------------
        xs = sorted(model.road_x) + [w]
        ys = sorted(model.road_y) + [h]
        for i in range(len(xs) - 1):
            for j in range(len(ys) - 1):
                x0, x1, y0, y1 = xs[i] + 1, xs[i + 1] - 1, ys[j] + 1, ys[j + 1] - 1
                if x1 < x0 or y1 < y0:
                    continue
                ax.add_patch(
                    FancyBboxPatch(
                        (x0 - 0.44, y0 - 0.44), x1 - x0 + 0.88, y1 - y0 + 0.88,
                        boxstyle="round,pad=0,rounding_size=0.25",
                        facecolor=BLOCK, edgecolor="#2a3b5e", lw=0.6, zorder=1,
                    )
                )

        # --- buildings ------------------------------------------------------
        for b in model.buildings:
            x, y, kind = b["x"], b["y"], b["kind"]
            if kind == "park":
                ax.add_patch(Rectangle((x - 0.4, y - 0.4), 0.8, 0.8, color="#1b3a35", zorder=2, lw=0))
                ax.add_patch(Circle((x - 0.1, y + 0.05), 0.2, color="#3aa876", zorder=3, lw=0))
                ax.add_patch(Circle((x + 0.15, y - 0.12), 0.15, color="#2f8a63", zorder=3, lw=0))
                continue
            palette = BUILDING_COLORS[kind]
            colour = palette[int(b["tone"] * len(palette)) % len(palette)]
            lift = 0.05 * b["h"]
            ax.add_patch(Rectangle((x - 0.38 + 0.06, y - 0.38 - 0.05), 0.76, 0.76 + lift, color="#000000", alpha=0.35, zorder=2, lw=0))
            ax.add_patch(Rectangle((x - 0.38, y - 0.38), 0.76, 0.76, color=_mix(colour, "#0b1220", 0.45), zorder=3, lw=0))
            ax.add_patch(Rectangle((x - 0.38, y - 0.38 + lift), 0.76, 0.76, facecolor=colour, edgecolor="#ffffff", lw=0.3, alpha=0.95, zorder=4))


        for plant in model.recycling_centers:
            px, py, size = plant.pos[0], plant.pos[1], plant.size
            ax.add_patch(
                FancyBboxPatch(
                    (px - 0.46, py - 0.46), size - 0.08, size - 0.08,
                    boxstyle="round,pad=0,rounding_size=0.25",
                    facecolor="#12423f", edgecolor="#2dd4b4", lw=1.4, zorder=5,
                )
            )
            ax.text(px + 0.46, py + 0.62, "♻", color="#7ff0d8", ha="center", va="center", fontsize=17, zorder=6)
            ax.text(px + 0.46, py - 0.28, f"RECYCLING {plant.uid}", color="#9ff6e3", ha="center", va="center", fontsize=5.5, zorder=6)

        # --- landfill -------------------------------------------------------
        lf = model.landfill
        lx, ly = lf.pos
        ax.add_patch(
            FancyBboxPatch(
                (lx - 0.78, ly - 0.78), 1.56, 1.56, boxstyle="round,pad=0,rounding_size=0.25",
                facecolor="#3b2e26", edgecolor="#ffb23e", lw=1.4, ls=(0, (3, 2)), zorder=5,
            )
        )
        ax.add_patch(Wedge((lx, ly - 0.1), 0.55, 0, 180, color="#7d6150", zorder=6, lw=0))
        ax.add_patch(Wedge((lx, ly - 0.1), 0.32, 0, 180, color="#8e7059", zorder=6, lw=0))

        canvas = FigureCanvasAgg(fig)
        canvas.draw()
        _STATIC_CACHE[key] = np.asarray(canvas.buffer_rgba()).copy()
    return _STATIC_CACHE[key]


# ----------------------------------------------------------------------
# Fast per-frame renderer (Pillow)
# ----------------------------------------------------------------------
# Drawing the ~100 moving shapes with matplotlib and re-encoding the whole
# figure cost ~60 ms per frame. Pillow draws the same overlay on top of the
# cached background in ~10 ms, which is what makes the animation smooth.
_SS = 2                       # super-sampling factor (anti-aliasing)
_FONTS: dict = {}


def _font(px: float, bold: bool = False):
    key = (round(px), bold)
    if key not in _FONTS:
        path = font_manager.findfont(
            font_manager.FontProperties(family="DejaVu Sans", weight="bold" if bold else "normal")
        )
        _FONTS[key] = ImageFont.truetype(path, key[0])
    return _FONTS[key]


def _rgba(colour: str, alpha: int = 255):
    return (int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16), alpha)


@_locked
def _render_city_png(model, frac: float = 1.0) -> bytes:
    """Return the current city as PNG bytes (``frac`` interpolates truck motion)."""
    static = _static_layer(model)
    n = static.shape[0]
    cs = n / model.width
    k = _SS
    layer = Image.new("RGBA", (n * k, n * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    def P(x: float, y: float):
        """Cell coordinates (y up, like Mesa) -> pixel coordinates."""
        return ((x + 0.5) * cs * k, (model.height - 1 - y + 0.5) * cs * k)

    def label(x, y, s, size, fill, bold=False):
        d.text(P(x, y), s, font=_font(size * k, bold), fill=fill, anchor="mm")

    # plant counters and landfill status (the boxes are in the cached layer)
    for plant in model.recycling_centers:
        label(plant.pos[0] + 0.46, plant.pos[1] + 0.05, f"{plant.processed} u", 9.5, _rgba("#d9fff7"), True)
    lf = model.landfill
    lx, ly = lf.pos
    label(lx, ly + 1.0, "LANDFILL", 9, _rgba("#ffd9a1"))
    label(lx, ly - 0.62, f"queue {lf.queue_length} · {lf.processed_trucks} served", 7.5,
          _rgba("#ffffff" if lf.queue_length else "#b6c4dc"))

    # --- bins -----------------------------------------------------------
    for bin_agent in model.bins:
        x, y = bin_agent.pos
        vx, hy = x in model.road_x, y in model.road_y
        sign = -1 if (x * 7 + y * 3) % 2 else 1
        dx = sign * 0.3 if vx else 0.0
        dy = (sign * 0.3 if hy and not vx else (0.3 if hy else 0.0))
        if x + dx > model.width - 1 or x + dx < 0:
            dx = -dx
        cx, cy = P(x + dx, y + dy)
        r = 0.3 * cs * k
        ratio = bin_agent.fill_ratio
        colour = bin_color(ratio)
        if bin_agent.is_full:
            d.ellipse([cx - 2.1 * r, cy - 2.1 * r, cx + 2.1 * r, cy + 2.1 * r], fill=(255, 68, 87, 55))
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=_rgba("#0c1526"), outline=(255, 255, 255, 235), width=k)
        d.pieslice([cx - r, cy - r, cx + r, cy + r], -90, -90 + 360 * max(ratio, 0.03), fill=_rgba(colour))
        ri = r * 0.64
        d.ellipse([cx - ri, cy - ri, cx + ri, cy + ri], fill=_rgba("#0c1526"))
        label(x + dx, y + dy - 0.52, f"B{bin_agent.unique_id}", 7.5, _rgba("#cfdcf3"))
        assigned = bin_agent.assigned_truck
        if assigned is not None:
            label(x + dx, y + dy + 0.52, f"→T{assigned.unique_id}", 7.5, _rgba("#ffb23e"))

    # --- trucks (interpolated between previous and current cell) ---------
    groups: dict = {}
    for truck in model.trucks:
        groups.setdefault(tuple(truck.pos), []).append(truck)
    for truck in model.trucks:
        pos = tuple(truck.pos)
        px, py = getattr(truck, "prev_pos", pos)
        tx = _lerp(px, pos[0], frac)
        ty = _lerp(py, pos[1], frac)
        moving = (px, py) != pos
        heading = getattr(truck, "heading", 0.0)
        if moving:
            heading = 0.0 if pos[0] > px else 180.0 if pos[0] < px else 90.0 if pos[1] > py else 270.0
            truck.heading = heading
        ux, uy = math.cos(math.radians(heading)), math.sin(math.radians(heading))
        tx, ty = tx + uy * 0.14, ty - ux * 0.14                     # right-hand lane
        group = groups[pos]
        if not moving and len(group) > 1:
            tx += (group.index(truck) - (len(group) - 1) / 2) * 0.62
            ty -= 0.55 if pos == tuple(lf.pos) else 0.0
        colour = TRUCK_COLORS.get(truck.state, "#424242")
        length, width = 0.84, 0.42

        def poly(points, fill, outline=None):
            pts = [P(tx + a_ * ux - b_ * uy, ty + a_ * uy + b_ * ux) for a_, b_ in points]
            d.polygon(pts, fill=fill, outline=outline)

        poly([(-length / 2, -width / 2), (length / 2, -width / 2), (length / 2, width / 2), (-length / 2, width / 2)],
             _rgba(colour), (255, 255, 255, 235))
        poly([(0.18, -width / 2 + 0.03), (length / 2, -width / 2 + 0.03), (length / 2, width / 2 - 0.03), (0.18, width / 2 - 0.03)],
             _rgba(_mix(colour, "#ffffff", 0.4)))
        label(tx, ty + 0.55, f"T{truck.unique_id}", 8.5, _rgba("#ffffff"), True)
        if truck.load:
            x0, y0 = P(tx - 0.3, ty - 0.38)
            x1, y1 = P(tx + 0.3, ty - 0.45)
            d.rectangle([x0, y0, x1, y1], fill=_rgba("#06101f"))
            d.rectangle([x0, y0, x0 + (x1 - x0) * truck.load / truck.capacity, y1], fill=_rgba(colour))

    overlay = layer.reduce(k)            # fast box filter = 2x anti-aliasing
    frame = Image.fromarray(static, "RGBA")
    frame.alpha_composite(overlay)
    out = io.BytesIO()
    frame.convert("RGB").save(out, format="PNG", compress_level=1)
    return out.getvalue()


@_locked
def _draw_charts(model) -> Figure:
    """Two stacked history charts built from the model's DataCollector."""
    fig = Figure(figsize=(6.2, 4.6), dpi=100, facecolor="#0f192b")
    df = model.datacollector.get_model_vars_dataframe()
    ax1, ax2 = fig.subplots(2, 1, sharex=True)
    for ax in (ax1, ax2):
        ax.set_facecolor("#0f192b")
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
        for s in ("left", "bottom"):
            ax.spines[s].set_color("#2a3c5e")
        ax.tick_params(colors=MUTED, labelsize=7)
        ax.grid(color="#1c2a44", lw=0.6)
    ax1.plot(df.index, df["Collected"], color="#ffb23e", lw=1.8, label="Collected")
    ax1.plot(df.index, df["Dumped"], color="#a98bff", lw=1.6, label="Landfilled")
    ax1.plot(df.index, df["Recycled"], color="#2dd4b4", lw=1.6, label="Recycled")
    ax1.set_title("Waste flow (cumulative units)", color=INK, fontsize=8, loc="left")
    ax1.legend(frameon=False, fontsize=7, labelcolor=MUTED, loc="upper left")
    ax2.fill_between(df.index, df["AvgBinFill"] * 100, color="#4aa3ff", alpha=0.25)
    ax2.plot(df.index, df["AvgBinFill"] * 100, color="#4aa3ff", lw=1.6, label="Avg bin fill %")
    ax2.plot(df.index, df["TruckUtilization"] * 100, color="#a98bff", lw=1.4, label="Fleet load %")
    ax2.set_ylim(0, 100)
    ax2.set_title("Network load (%)", color=INK, fontsize=8, loc="left")
    ax2.legend(frameon=False, fontsize=7, labelcolor=MUTED, loc="upper left", ncol=2)
    ax2.set_xlabel("tick", color=MUTED, fontsize=7)
    fig.tight_layout()
    return fig


# ----------------------------------------------------------------------
# Small HTML helpers
# ----------------------------------------------------------------------
CSS = """
.v-application, .v-application--wrap, body { background:#080f1b !important; color:#e7eef9 !important; }
.v-application .v-card, .v-application .theme--light.v-card { background:#0f192b !important; color:#e7eef9 !important; border:1px solid #1c2a44; }
.v-application .v-toolbar, .v-application .v-app-bar { background:#0b1424 !important; }
.v-application .v-label, .v-application .theme--light.v-label { color:#8497b6 !important; }
.v-application .v-card__title, .v-application .v-card__text, .v-application p,
.v-application .markdown-body, .v-application .markdown-body * { color:#e7eef9 !important; background:transparent !important; }
.errbox { font:12px/1.4 monospace; color:#ff9aa5; background:#2a0f17; border:1px solid #7a2433; border-radius:8px; padding:8px; white-space:pre-wrap; }
.kpi { border-left:3px solid var(--c); background:#132038; border-radius:10px; padding:8px 12px; min-width:118px; flex:1; }
.kpi .k { font:500 10px monospace; letter-spacing:.08em; text-transform:uppercase; color:#8497b6; }
.kpi .v { font:600 26px/1.15 'Arial Narrow',sans-serif; color:#e7eef9; }
.kpi .s { font:400 10.5px monospace; color:#5b6d8b; }
.msg { font:12px/1.5 monospace; color:#b9c6dc; border-bottom:1px dashed #172540; padding:1px 0; }
.msg b { margin-right:6px; }
.truckrow { display:flex; justify-content:space-between; align-items:center; font:13px monospace; padding:4px 0; }
"""


def kpi(label: str, value: str, sub: str, colour: str) -> str:
    return (
        f'<div class="kpi" style="--c:{colour}"><div class="k">{label}</div>'
        f'<div class="v">{value}</div><div class="s">{sub}</div></div>'
    )


# ----------------------------------------------------------------------
# Solara entry point
# ----------------------------------------------------------------------
def _advance(model) -> None:
    """Run one tick. Safe to call from the play thread or a button handler.

    Everything the UI needs afterwards (sub-frame fraction, message log) is
    stored on the model itself, so the play thread never has to write Solara
    reactive values. Writing reactives from the thread made Solara re-render
    in a loop ("Too many renders triggered").
    """
    with _LOCK:
        for truck in model.trucks:
            truck.prev_pos = truck.pos
        model.step()
        model.ui_frac = 0.0
        log = model.__dict__.setdefault("ui_log", [])
        log[:0] = [f"t{model.step_count:03d}  {m}" for m in reversed(model.messages)]
        del log[60:]


@solara.component
def CityView(model, frame_key):
    """The map only. It re-renders on every animation frame, the rest of the
    page (KPIs, fleet, charts, messages) only once per tick."""
    _ = frame_key.value                      # subscribe to frame changes
    model.ui_busy_city = True
    solara.use_effect(lambda: setattr(model, "ui_busy_city", False), dependencies=None)
    png = _render_city_png(model, getattr(model, "ui_frac", 1.0))
    solara.Image(png, width="100%")


@solara.component
def Page():
    """Root component picked up by ``solara run app.py``."""
    n_bins = solara.use_reactive(10)
    n_trucks = solara.use_reactive(4)
    seed = solara.use_reactive(42)
    reset_counter = solara.use_reactive(0)
    playing = solara.use_reactive(False)
    started = solara.use_reactive(False)
    speed = solara.use_reactive(2.0)
    tick_key = solara.use_reactive(0)       # bumped once per tick -> redraw KPIs, fleet, log
    frame_key = solara.use_reactive(0)      # bumped once per frame -> redraw the map only
    _ = tick_key.value
    last_error = solara.use_reactive("")

    model = solara.use_memo(
        lambda: WasteManagementModel(
            width=WIDTH, height=HEIGHT, n_bins=n_bins.value, n_trucks=n_trucks.value, seed=seed.value,
        ),
        dependencies=[n_bins.value, n_trucks.value, seed.value, reset_counter.value],
    )

    # Render handshake: the play thread must not push a new frame while a
    # redraw is still in progress, otherwise Solara aborts with "Too many
    # renders triggered". ``ui_busy`` is True from the start of a render
    # until the effect below runs (i.e. after it has been committed).
    model.ui_busy = True
    solara.use_effect(lambda: setattr(model, "ui_busy", False), dependencies=None)

    # --- control callbacks (main thread) --------------------------------
    def start():
        last_error.value = ""
        started.value = True
        playing.value = True

    def pause():
        playing.value = False

    def step_once():
        playing.value = False
        started.value = True
        _advance(model)
        model.ui_frac = 1.0
        tick_key.value += 1
        frame_key.value += 1

    def reset():
        playing.value = False
        started.value = False
        last_error.value = ""
        reset_counter.value += 1

    def new_city():
        seed.value = int(time.time()) % 100000

    def on_bins(value: int):
        n_bins.value = value

    def on_trucks(value: int):
        n_trucks.value = value

    # --- automatic play loop (background thread) ------------------------
    # The loop only changes the *model*; each ``yield`` makes Solara redraw
    # exactly once, which keeps the page responsive.
    def wait_until_idle(cancel, timeout=4.0):
        """Block until the previous redraws have been committed."""
        start_wait = time.time()
        while (getattr(model, "ui_busy", False) or getattr(model, "ui_busy_city", False)) \
                and not cancel.is_set() and time.time() - start_wait < timeout:
            time.sleep(0.005)

    def play_loop(cancel):
        try:
            wait_until_idle(cancel)                      # let the Start click finish rendering
            while playing.value and not cancel.is_set():
                _advance(model)
                wait_until_idle(cancel)
                tick_key.value += 1                      # KPIs, fleet, messages, charts
                # Pace the frames against the clock so the simulation speed
                # stays constant whatever the rendering costs.
                tick_len = TICK_SECONDS / max(0.25, speed.value)
                subframes = max(2, min(MAX_SUBFRAMES, round(TARGET_FPS * tick_len)))
                frame_dt = tick_len / subframes
                due = time.time()
                for k in range(1, subframes + 1):
                    if cancel.is_set() or not playing.value:
                        break
                    model.ui_frac = k / subframes
                    wait_until_idle(cancel)
                    frame_key.value += 1                 # map only
                    due += frame_dt
                    time.sleep(max(0.0, due - time.time()))
        except Exception:  # show the problem on the page instead of failing silently
            import traceback
            last_error.value = traceback.format_exc()
            playing.value = False

    solara.use_thread(play_loop, dependencies=[playing.value, model], intrusive_cancel=False)

    # --- figures (only rebuilt when their inputs change) -----------------
    chart_fig = solara.use_memo(
        lambda: _draw_charts(model),
        dependencies=[model.step_count // 5, id(model)],   # charts are costly: refresh every 5 ticks
    )

    # --- derived numbers ------------------------------------------------
    with _LOCK:
        full = sum(1 for b in model.bins if b.is_full)
        load = sum(t.load for t in model.trucks)
        cap = sum(t.capacity for t in model.trucks) or 1
        collected, dumped, recycled = model.waste_collected, model.waste_dumped, model.waste_recycled
        contracts, served = model.contracts_awarded, model.landfill.processed_trucks
        fleet = [(t.unique_id, t.state, t.load, t.capacity) for t in model.trucks]
        tick_now = model.step_count
    diverted = f"{round(100 * recycled / dumped)}% diverted" if dumped else "35% target"

    solara.Style(CSS)
    with solara.AppBar():
        solara.AppBarTitle("Smart City Waste Control · Multi-agent simulation")

    with solara.Sidebar():
        with solara.Card("Simulation", margin=1):
            with solara.Row():
                if playing.value:
                    solara.Button("Pause", color="primary", on_click=pause)
                else:
                    solara.Button("Resume" if started.value else "Start", color="primary", on_click=start)
                solara.Button("Step", on_click=step_once)
                solara.Button("Reset", color="error", on_click=reset)
            solara.SliderFloat("Speed (×)", value=speed, min=0.5, max=8.0, step=0.5)
            solara.SliderInt("Number of bins", value=n_bins.value, min=1, max=20, step=1, on_value=on_bins)
            solara.SliderInt("Number of trucks", value=n_trucks.value, min=1, max=10, step=1, on_value=on_trucks)
            solara.Button("New city", outlined=True, on_click=new_city)
            solara.Markdown(("**Running**" if playing.value else "**Paused**") + f" · **Tick:** {tick_now} · **Seed:** {seed.value} · **Grid:** {WIDTH}×{HEIGHT}")

        if last_error.value:
            with solara.Card("Error (please send this to your assistant)", margin=1):
                solara.HTML(tag="div", unsafe_innerHTML=f'<div class="errbox">{last_error.value}</div>')

        with solara.Card("Fleet", margin=1):
            for uid, state, t_load, t_cap in fleet:
                colour = TRUCK_COLORS.get(state, "#999")
                solara.HTML(
                    tag="div",
                    unsafe_innerHTML=(
                        f'<div class="truckrow"><span><span style="color:{colour}">■</span> '
                        f'Truck {uid}</span><span>{TRUCK_LABELS.get(state, state)} · '
                        f'{t_load}/{t_cap}</span></div>'
                    ),
                )

        with solara.Card("Agent messages", margin=1):
            with _LOCK:
                lines = list(getattr(model, "ui_log", []))[:14] or ["Waiting for the first events…"]
            solara.HTML(tag="div", unsafe_innerHTML="".join(f'<div class="msg">{line}</div>' for line in lines))

    # --- KPI row ----------------------------------------------------------
    solara.HTML(
        tag="div",
        unsafe_innerHTML=(
            '<div style="display:flex;gap:8px;flex-wrap:wrap;margin:6px 8px">'
            + kpi("Collected", f"{collected:,}", "units from bins", "#ffb23e")
            + kpi("Landfilled", f"{dumped:,}", f"{served} truck loads", "#a98bff")
            + kpi("Recycled", f"{recycled:,}", diverted, "#2dd4b4")
            + kpi("CNP contracts", f"{contracts}", "tasks awarded", "#4aa3ff")
            + kpi("Full bins", f"{full}/{len(model.bins)}", "awaiting service" if full else "all under 80%", "#ff5d6c")
            + kpi("Fleet load", f"{round(100 * load / cap)}%", f"{load}/{cap} units", "#3ddc97")
            + "</div>"
        ),
    )

    with solara.Row(style={"flex-wrap": "wrap", "align-items": "flex-start"}):
        with solara.Card("City map", margin=1, style={"flex": "1 1 560px"}):
            CityView(model, frame_key)
        with solara.Card("Live statistics", margin=1, style={"flex": "1 1 420px"}):
            solara.FigureMatplotlib(chart_fig, format="png", dependencies=[chart_fig])
