"""Tiny local web UI (stdlib only). Bound to 127.0.0.1 by default."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Callable

from .store import Store

log = logging.getLogger(__name__)


def make_server(host: str, port: int, store: Store, status: Callable[[], dict]) -> ThreadingHTTPServer:
    page = resources.files("poe2pricer").joinpath("static/index.html").read_bytes()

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
            if self.path in ("/", "/index.html"):
                self._send(200, page, "text/html; charset=utf-8")
            elif self.path == "/api/items":
                self._json({"items": store.snapshot(), "status": status()})
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            # Simple CSRF guard: browsers send Origin on cross-site POSTs.
            origin = self.headers.get("Origin")
            if origin and not origin.startswith((f"http://{host}:{port}", f"http://localhost:{port}")):
                self._send(403, b"forbidden", "text/plain")
                return
            if self.path == "/api/clear":
                store.clear()
                self._json({"ok": True})
            elif self.path.startswith("/api/remove/"):
                try:
                    store.remove(int(self.path.rsplit("/", 1)[1]))
                except ValueError:
                    pass
                self._json({"ok": True})
            else:
                self._send(404, b"not found", "text/plain")

    return ThreadingHTTPServer((host, port), Handler)


def serve_in_background(host: str, port: int, store: Store, status: Callable[[], dict]) -> ThreadingHTTPServer:
    server = make_server(host, port, store, status)
    threading.Thread(target=server.serve_forever, daemon=True, name="web").start()
    return server
