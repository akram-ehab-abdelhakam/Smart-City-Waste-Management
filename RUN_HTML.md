# Run the original HTML UI on the live Mesa backend

1. Put these files in your project folder (next to model.py / agents.py):
   `server.py`, `city_simulation.html`, and the updated `agents.py`, `model.py`.
2. Install Mesa (once):  `pip install "mesa>=2.4,<3"`
3. Start:  `python server.py`  (or double-click `run_html.bat`).
   Chrome opens http://127.0.0.1:8000/ and the simulation starts by itself.

Options: `python server.py --port 9000 --bins 12 --trucks 5 --seed 3 --no-browser`

You can also double-click `city_simulation.html` while `server.py` is running
(it then talks to http://127.0.0.1:8000; use `?api=http://host:port` for another address).

API: GET /api/state, GET /api/init, GET /api/stream (SSE), POST /api/control
({"action": "play|pause|toggle|step|reset|newcity|speed|params", ...}).
The top-right badge shows "LIVE · Mesa x.y.z" when connected.
