"""Local web dashboard for LMU laps.

    python dashboard.py            then open http://localhost:8765 (opens automatically)

This file is the web server: it hands out the pages in web/ and answers their questions. The answers themselves come from
api.py (sessions, laps, turns, track, setup), overlaycontrol.py (the overlays) and housekeeping.py (clean-up, deleting sessions).
It only listens on this computer."""
from __future__ import annotations

import json
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from simtracker import aidrecorder, api, housekeeping, overlaycontrol, rivals, sessiondata, updater, whatsnew
from simtracker.paths import FROZEN, WEB_DIR
from simtracker.telemetry.finder import TelemetryNotFound, ask_for_folder, find_telemetry_dir

PORT = 8765
MAX_BODY, MAX_IMPORT = 100_000, 3_000_000          # bytes a page may send; a friend's lap file is bigger

STATIC = {   # address -> (file in web/, content type)
    "/": ("laps.html", "text/html; charset=utf-8"),
    "/turns": ("turns.html", "text/html; charset=utf-8"),
    "/setup": ("setup.html", "text/html; charset=utf-8"),
    "/common.js": ("common.js", "application/javascript; charset=utf-8"),
    "/trackview.js": ("trackview.js", "application/javascript; charset=utf-8"),
    "/common.css": ("common.css", "text/css; charset=utf-8"),
    "/plotly.min.js": ("plotly.min.js", "application/javascript; charset=utf-8"),
}

GET = {      # address -> the answer; q = what comes after the "?" in the address
    "/api/sessions": lambda q: api.sessions(q.get("all") == "1"),
    "/api/info": lambda q: api.info(q["file"]),
    "/api/laps": lambda q: api.laps(q["file"]),
    "/api/turns": lambda q: api.turns(q["file"], q.get("saved", "1") != "0"),
    "/api/compare": lambda q: api.compare(q["file"], q["ref"], q["other"]),
    "/api/trackmap": lambda q: api.track_map(q["file"]),
    "/api/edges": lambda q: api.edges(q["file"]),
    "/api/setup": lambda q: api.setup(q["file"], q.get("a"), q.get("b")),
    "/api/saved": lambda q: api.saved(q["file"]),
    "/api/status": lambda q: housekeeping.status(),
    "/api/update": lambda q: updater.status(),
    "/api/whatsnew": lambda q: whatsnew.status(q.get("all") == "1"),
    "/api/rivals": lambda q: rivals.status(),
    "/api/overlay": lambda q: overlaycontrol.running(),
    "/api/overlay/ref": lambda q: overlaycontrol.reference(q.get("track", ""), q.get("car_class", ""), float(q.get("length") or 0), q.get("known", "")),
    "/api/overlay/picked": lambda q: overlaycontrol.picked_label(q["file"]),
}

POST = {     # address -> what to do; b = the data the page sent
    "/api/saved/save": lambda b: api.save_lap(b["file"], int(b["lap"])),
    "/api/saved/delete": lambda b: api.delete_saved(b["file"], str(b["id"])),
    "/api/shared/import": lambda b: api.import_lap(b["file"], b.get("lap")),
    "/api/turns/rename": lambda b: api.rename_turn(b["file"], int(b["number"]), str(b.get("name", ""))),
    "/api/sessions/delete": lambda b: housekeeping.delete_sessions(list(b.get("names") or [])),
    "/api/overlay": lambda b: overlaycontrol.switch(str(b.get("kind", "")), str(b.get("action", "")), PORT),
    "/api/overlay/lines": lambda b: overlaycontrol.remember_lines(str(b.get("track", "")), float(b.get("length") or 0), list(b.get("lines") or [])),
    "/api/overlay/ref/set": lambda b: overlaycontrol.pick(b["file"], str(b["target"])),
    "/api/whatsnew/seen": lambda b: whatsnew.mark_seen(),
    "/api/update/install": lambda b: updater.install(),          # downloads, then this program closes and starts again
}


class Handler(BaseHTTPRequestHandler):
    def _send(self, body: bytes, ctype: str, status: int = 200, headers: dict | None = None) -> None:
        try:
            self.send_response(status)
            for k, v in {"Content-Type": ctype, "Content-Length": str(len(body)), "Cache-Control": "no-store", **(headers or {})}.items():     # no-store: always the latest page code
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:              # the page was closed or reloaded before the answer was ready
            self.close_connection = True

    def _send_json(self, data, status: int = 200) -> None:
        self._send(json.dumps(data).encode(), "application/json", status)

    def _answer(self, question, given: dict) -> None:
        try:
            data = question(given)
            self._send_json({"ok": True} if data is None else data)
        except Exception as e:
            self._send_json({"error": str(e)}, 500)

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path in STATIC:
            name, ctype = STATIC[url.path]
            self._send((WEB_DIR / name).read_bytes(), ctype)
        elif url.path == "/api/export":
            self._export(q)
        elif url.path in GET:
            self._answer(GET[url.path], q)
        else:
            self._send(b"not found", "text/plain", 404)

    def _export(self, q: dict) -> None:
        try:
            body, name = api.export_lap(q["file"], q.get("lap"), q.get("saved"), q.get("name", ""))
        except Exception as e:
            return self._send_json({"error": str(e)}, 500)
        self._send(body, "application/octet-stream", 200, {"Content-Disposition": f'attachment; filename="{name}"'})

    def do_POST(self):
        """Everything that changes something. Only accepted from this dashboard's own pages."""
        origin, path = self.headers.get("Origin"), urlparse(self.path).path
        if origin and origin not in (f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"):
            return self._send_json({"error": "forbidden"}, 403)
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send_json({"error": "expected JSON"}, 415)
        if path not in POST:
            return self._send(b"not found", "text/plain", 404)
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if size > (MAX_IMPORT if path == "/api/shared/import" else MAX_BODY):
                return self._send_json({"error": "too large"}, 413)
            body = json.loads(self.rfile.read(size) or b"{}")
        except (ValueError, ConnectionError) as e:
            return self._send_json({"error": str(e)}, 500)
        self._answer(POST[path], body)

    def log_message(self, *a):            # keep the console quiet
        pass


def _already_running() -> bool:
    """True when a SimTracker dashboard already answers on our port (double-clicked twice)."""
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=1):
            return True
    except OSError:
        return False


def _stop_with(message: str) -> None:
    print("\n" + message)
    if FROZEN:                                   # the double-click program: keep the window open so the text can be read
        try:
            input("\nPress Enter to close this window.")
        except EOFError:
            pass
    sys.exit(1)


def main():
    url = f"http://localhost:{PORT}"
    if _already_running():
        print(f"SimTracker is already running, opening {url}")
        webbrowser.open(url)
        return
    try:
        sessiondata.FOLDER = find_telemetry_dir()
    except TelemetryNotFound:
        sessiondata.FOLDER = ask_for_folder()
        if sessiondata.FOLDER is None:
            _stop_with("No Telemetry folder chosen.\n"
                       "Start SimTracker again and pick the folder called Telemetry, inside the game's UserData folder\n"
                       "(or set the LMU_TELEMETRY_DIR environment variable).")
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        _stop_with(f"Could not start on port {PORT}: {e}\nSomething else is using that port.")
    print("SimTracker is running. Keep this window open while you use it; close it to stop.")
    print(f"Reading sessions from {sessiondata.FOLDER}\nDashboard: {url}  (Ctrl+C to stop)")
    if "--after-update" not in sys.argv:           # after an update the page that is already open reloads itself
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    updater.leftovers_cleanup()
    updater.start_background()
    housekeeping.start()
    aidrecorder.start_if_wanted()
    rivals.start()                                  # listens to the game for the fastest laps of other drivers (see rivals.py)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
