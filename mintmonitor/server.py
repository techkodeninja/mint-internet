"""Authenticated dashboard, monitoring API and opt-in gateway management."""
import base64
import hmac
import json
import logging
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .g4ar import ManagementError, managers_for

STATIC = Path(__file__).with_name("static")
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/manage.js": ("manage.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}

def authorized(header, settings):
    if header.startswith("Bearer ") and settings.token:
        return hmac.compare_digest(header[7:].encode(), settings.token.encode())
    if header.startswith("Basic "):
        expected = f"{settings.username}:{settings.password}".encode()
        try:
            return hmac.compare_digest(base64.b64decode(header[6:], validate=True), expected)
        except (ValueError, UnicodeError):
            return False
    return False

def handler_factory(settings, storage):
    connections = {c.id: c for c in settings.connections}
    managers = managers_for(settings.connections)
    def status(connection):
        last = storage.latest("samples", connection.id)
        return {
            "id": connection.id, "name": connection.name, "adapter": connection.adapter,
            "gateway_url": connection.gateway, "ping_target": connection.ping_target,
            "management_enabled": connection.id in managers,
            "speed_enabled": bool(connection.speed_host), "interval_seconds": settings.interval,
            "latest": last, "stale": last is None or time.time() - last["ts"] > max(180, settings.interval * 3),
            "uptime_24h": storage.uptime(connection.id, time.time() - 86400),
            "speed": storage.latest("speeds", connection.id),
        }

    class Handler(BaseHTTPRequestHandler):
        server_version = "MintInternet/0.1"
        sys_version = ""

        def log_message(self, fmt, *args):
            # Do not log raw request paths, tokens or user-provided content.
            logging.getLogger(__name__).debug("HTTP request handled")

        def send(self, code, data, media="application/json", extra=None):
            self.send_response(code)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; "
                             "style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def json(self, code, value, extra=None):
            self.send(code, json.dumps(value, allow_nan=False).encode(), extra=extra)

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path == "/healthz":
                self.json(200, {"status": "ok"})
                return
            if not authorized(self.headers.get("Authorization", ""), settings):
                self.json(401, {"error": "Authentication required"},
                          {"WWW-Authenticate": 'Basic realm="Mint Internet", charset="UTF-8"'})
                return
            if parsed.path in ASSETS:
                file, content_type = ASSETS[parsed.path]
                self.send(200, (STATIC / file).read_bytes(), content_type)
                return
            if parsed.path == "/api/v1/connections":
                self.json(200, {"connections": [status(c) for c in settings.connections]})
                return
            parts = parsed.path.strip("/").split("/")
            if len(parts) == 5 and parts[:3] == ["api", "v1", "connections"] and parts[3] in connections:
                cid, resource = parts[3:]
                if resource in ("wifi", "clients"):
                    self.management(cid, resource)
                    return
                if resource == "status":
                    self.json(200, status(connections[cid]))
                    return
                query = parse_qs(parsed.query)
                try:
                    hours = int(query.get("hours", ["24"])[0])
                    limit = int(query.get("limit", ["1000"])[0])
                    if not 1 <= hours <= 8760 or not 1 <= limit <= 10000:
                        raise ValueError
                except (ValueError, TypeError):
                    self.json(400, {"error": "hours must be 1–8760; limit must be 1–10000"})
                    return
                if resource in ("history", "speeds"):
                    table = "samples" if resource == "history" else "speeds"
                    self.json(200, {"items": storage.series(table, cid, time.time() - hours * 3600, limit)})
                    return
                if resource == "events":
                    self.json(200, {"items": storage.events(cid, min(limit, 1000))})
                    return
            self.json(404, {"error": "Not found"})

        def management(self, cid, resource, body=None):
            # Existing bearer tokens retain monitoring-only privileges.
            if not self.headers.get("Authorization", "").startswith("Basic ") or not authorized(self.headers.get("Authorization", ""), settings):
                self.json(403, {"error": "Gateway management requires dashboard administrator authentication."})
                return
            manager = managers.get(cid)
            if manager is None:
                self.json(403, {"error": "Gateway management is not configured for this connection."})
                return
            try:
                if resource == "wifi":
                    result = manager.wifi() if body is None else manager.update(body)
                elif resource == "clients" and body is None:
                    result = manager.clients()
                elif resource == "reboot" and body is not None:
                    result = manager.reboot(body)
                else:
                    self.json(405, {"error": "Unsupported management operation."})
                    return
                self.json(200, result)
            except ManagementError as error:
                self.json(error.status, {"error": str(error)})

        def do_POST(self):
            parts = urlsplit(self.path).path.strip("/").split("/")
            if len(parts) != 5 or parts[:3] != ["api", "v1", "connections"] or parts[3] not in managers or parts[4] not in ("wifi", "reboot"):
                self.json(405, {"error": "Management operation not enabled."}, {"Allow": "GET"})
                return
            if not self.headers.get("Authorization", "").startswith("Basic ") or not authorized(self.headers.get("Authorization", ""), settings):
                self.json(403, {"error": "Gateway management requires dashboard administrator authentication."})
                return
            # A non-simple custom header with no CORS and JSON prevents browser CSRF;
            # same-origin fetch metadata is also checked when present.
            if (self.headers.get("X-Mint-Action") != "confirmed" or
                self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none") or
                self.headers.get_content_type() != "application/json"):
                self.json(403, {"error": "Management requests require same-origin JSON and X-Mint-Action."})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 16384 or self.headers.get("Transfer-Encoding"):
                    raise ValueError
                self.connection.settimeout(10)
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError
            except (ValueError, UnicodeError, OSError):
                self.json(400, {"error": "Invalid management request body."})
                return
            self.management(parts[3], parts[4], body)

    return Handler

def serve(settings, storage):
    with ThreadingHTTPServer((settings.bind, settings.port), handler_factory(settings, storage)) as http:
        logging.info("Mint Internet listening on %s:%s", settings.bind, settings.port)
        http.serve_forever()
