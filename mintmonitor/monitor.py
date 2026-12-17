"""Independent connection polling and opt-in notifications."""
import json
import logging
import threading
import time
from urllib.request import Request, build_opener, HTTPRedirectHandler

from .probes import sample, speed_test

LOG = logging.getLogger(__name__)

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def post(url, body):
    req = Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"},
                  method="POST")
    with build_opener(NoRedirect()).open(req, timeout=8) as response:
        response.read(1024)

def notify(settings, connection, kind, message):
    text = f"[Mint Internet] {connection.name}: {message}"
    targets = []
    if settings.webhook:
        targets.append((settings.webhook, {"connection": connection.id, "event": kind, "message": message}))
    if settings.discord:
        targets.append((settings.discord, {"content": text, "allowed_mentions": {"parse": []}}))
    if settings.telegram_token and settings.telegram_chat:
        targets.append((f"https://api.telegram.org/bot{settings.telegram_token}/sendMessage",
                        {"chat_id": settings.telegram_chat, "text": text}))
    for url, payload in targets:
        try:
            post(url, payload)
        except Exception:
            # Never log URLs: they may contain webhook or bot tokens.
            LOG.warning("Notification delivery failed for %s (%s)", connection.id, kind)

def changes(previous, current, last_ip=None):
    events = []
    if previous is not None and previous["online"] != current["online"]:
        events.append(("recovered", "Internet probes are responding again.") if current["online"] else
                      ("outage", "Neither internet probe responded. Check the connection."))
    old_ip = last_ip or (previous or {}).get("public_ip")
    if old_ip and current.get("public_ip") and old_ip != current["public_ip"]:
        events.append(("ip_changed", "Public IPv4 address changed."))
    return events

class Monitor:
    def __init__(self, settings, storage):
        self.settings = settings
        self.storage = storage
        self.stop = threading.Event()
        self.speed_lock = threading.Lock()
        self.threads = []

    def start(self):
        for connection in self.settings.connections:
            thread = threading.Thread(target=self.loop, args=(connection,), daemon=True)
            thread.start()
            self.threads.append(thread)
        thread = threading.Thread(target=self.maintenance, daemon=True)
        thread.start()
        self.threads.append(thread)

    def maintenance(self):
        while not self.stop.is_set():
            try:
                self.storage.prune(self.settings.retention)
            except Exception:
                LOG.exception("Retention cleanup failed")
            self.stop.wait(3600)

    def loop(self, connection):
        last_ip = self.storage.last_ip(connection.id)
        previous = self.storage.latest("samples", connection.id)
        last_speed = self.storage.latest("speeds", connection.id)
        due = (last_speed["ts"] + connection.speed_interval) if last_speed else time.time()
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                current = sample(connection)
                self.storage.record("samples", connection.id, current)
                for kind, message in changes(previous, current, last_ip):
                    self.storage.event(connection.id, kind, message)
                    notify(self.settings, connection, kind, message)
                last_ip = current["public_ip"] or last_ip
                previous = current
                if (connection.speed_host and current["online"] and time.time() >= due
                        and self.speed_lock.acquire(blocking=False)):
                    try:
                        self.storage.record("speeds", connection.id, speed_test(connection))
                    finally:
                        due = time.time() + connection.speed_interval
                        self.speed_lock.release()
            except Exception:
                LOG.exception("Polling failed for %s", connection.id)
            self.stop.wait(max(1, self.settings.interval - (time.monotonic() - started)))
