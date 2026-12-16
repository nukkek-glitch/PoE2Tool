"""Tiny local web UI (stdlib only). Bound to 127.0.0.1 by default."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

from .paths import read_resource

if TYPE_CHECKING:
    from .__main__ import App

log = logging.getLogger(__name__)


def make_server(host: str, port: int, app: "App") -> ThreadingHTTPServer:
    page = read_resource("static/index.html")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # keep the console quiet
            log.debug("web: " + fmt, *args)

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj) -> None:
            self._send(200, json.dumps(obj).encode(), "application/json")

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                self._send(200, page, "text/html; charset=utf-8")
            elif path == "/api/items":
                self._json({"items": app.store.snapshot(), "status": app.status()})
            elif path == "/api/settings":
                self._json(app.settings())
            elif path == "/api/rates":
                self._json(app.rates())
            elif path == "/api/sales":
                self._json(app.sales.snapshot())
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            # Simple CSRF guard: browsers send Origin on cross-site POSTs.
            origin = self.headers.get("Origin")
            if origin and not origin.startswith((f"http://{host}:{port}", f"http://localhost:{port}")):
                self._send(403, b"forbidden", "text/plain")
                return
            url = urlparse(self.path)
            parts = url.path.strip("/").split("/")  # ["api", action, optional id]
            if len(parts) < 2 or parts[0] != "api":
                self._send(404, b"not found", "text/plain")
                return
            action = parts[1]
            entry_id = None
            if len(parts) > 2:
                try:
                    entry_id = int(parts[2])
                except ValueError:
                    self._send(400, b"bad id", "text/plain")
                    return
            if action == "clear":
                source = parse_qs(url.query).get("source", [None])[0]
                app.store.clear(source)
            elif action == "remove" and entry_id is not None:
                app.store.remove(entry_id)
            elif action == "sale-remove" and entry_id is not None:
                app.sales.remove(entry_id)
            elif action == "recheck":
                app.recheck(entry_id)
            elif action == "poll":
                self._json({"ok": True, "message": app.poll_now()})
                return
            elif action == "settings":
                # JSON only: a plain cross-site form can't send this content type.
                if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                    self._send(415, b"json expected", "text/plain")
                    return
                try:
                    length = min(int(self.headers.get("Content-Length") or 0), 64 * 1024)
                    body = json.loads(self.rfile.read(length) or b"{}")
                    message = app.apply_settings(body if isinstance(body, dict) else {})
                except (ValueError, OSError) as exc:
                    self._json({"ok": False, "message": str(exc)})
                    return
                self._json({"ok": True, "message": message})
                return
            else:
                self._send(404, b"not found", "text/plain")
                return
            self._json({"ok": True})

    return ThreadingHTTPServer((host, port), Handler)


def serve_in_background(host: str, port: int, app: "App") -> ThreadingHTTPServer:
    server = make_server(host, port, app)
    threading.Thread(target=server.serve_forever, daemon=True, name="web").start()
    return server
