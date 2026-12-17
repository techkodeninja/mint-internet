"""Independent connection polling and opt-in notifications."""
import json
import logging
import threading
import time
from pathlib import Path
from urllib.request import Request, build_opener, HTTPRedirectHandler

from .probes import sample, speed_test
from .ddns import synchronize
from .ookla import Ookla, OoklaError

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

class SignalWatch:
    """Alert when a band's signal drops below a threshold, once per drop."""
    def __init__(self, rsrp_threshold, sinr_threshold, cooldown_minutes):
        self.limits = (("rsrp", "RSRP", "dBm", rsrp_threshold), ("sinr", "SINR", "dB", sinr_threshold))
        self.cooldown = cooldown_minutes * 60
        self.weak = {}
        self.sent = {}

    def check(self, current, now):
        gateway = current.get("gateway") or {}
        if gateway.get("status") != "available":
            return []
        events = []
        for band in ("5g", "4g"):
            info = (gateway.get("signal") or {}).get(band) or {}
            readings = [(label, unit, limit, info[key]) for key, label, unit, limit in self.limits
                        if info.get(key) is not None]
            if not readings:
                continue
            # A missing reading keeps its last state, so it cannot cause a repeat alert.
            state = self.weak.setdefault(band, {})
            was_weak = any(state.values())
            state.update({label: value < limit for label, _, limit, value in readings})
            low = [f"{label} {value:g} {unit} (threshold {limit} {unit})"
                   for label, unit, limit, value in readings if value < limit]
            last = self.sent.get(band)
            if low and not was_weak and (last is None or now - last >= self.cooldown):
                self.sent[band] = now
                events.append(("weak_signal", f"Weak {band.upper()} signal: {', '.join(low)}."))
        return events

class Monitor:
    def __init__(self, settings, storage):
        self.settings = settings
        self.storage = storage
        self.stop = threading.Event()
        self.speed_state_lock = threading.Lock()
        self.speed_running = None
        self.threads = []
        self.ookla = Ookla(Path(settings.db).parent)
        self.speed_setup_lock = threading.Lock()
        # Detect an existing CLI at startup only if previously configured.
        if any(self.speed_config(c)["provider"] == "ookla" for c in settings.connections):
            self.ookla.detect()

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

    def speed_config(self, connection):
        return self.storage.speed_settings(connection.id) or {
            "provider":"iperf3" if connection.speed_host else "off",
            "automatic":bool(connection.speed_host),
            "interval":connection.speed_interval,
            "ookla_accepted":False,
        }

    def speed_status(self, connection):
        with self.speed_state_lock:
            return self.speed_running == connection.id

    def speed_info(self, connection):
        config = self.speed_config(connection)
        provider = config["provider"]
        enabled = ((provider == "iperf3" and bool(connection.speed_host)) or
                   (provider == "ookla" and config["ookla_accepted"] and self.ookla.ready()))
        latest = self.storage.latest("speeds", connection.id)
        running = self.speed_status(connection)
        next_due = None
        if enabled and config["automatic"] and not running:
            next_due = latest["ts"] + config["interval"] if latest else time.time()
        return {"speed_enabled":enabled,"speed_running":running,
                "speed_provider":provider,"speed_automatic":config["automatic"],
                "speed_interval":config["interval"],"speed_next":next_due,
                "speed_iperf_available":bool(connection.speed_host),
                "speed_ookla_available":self.ookla.available(),
                "speed_ookla_ready":self.ookla.ready(),
                "speed_ookla_accepted":config["ookla_accepted"]}

    def configure_speed(self, connection, body):
        if (set(body) != {"provider","automatic","interval","accept_ookla","confirm"}
                or body["confirm"] is not True or type(body["automatic"]) is not bool
                or type(body["accept_ookla"]) is not bool or type(body["interval"]) is not int
                or body["provider"] not in ("off","iperf3","ookla")):
            raise ValueError("Invalid speed test settings.")
        provider, interval = body["provider"], body["interval"]
        minimum = 3600 if provider == "ookla" else 300
        if not minimum <= interval <= 86400:
            raise ValueError(f"Interval must be {minimum}–86400 seconds.")
        if provider == "iperf3" and not connection.speed_host:
            raise ValueError("Configure an authorized iperf3 speed_host in config.json first.")
        if provider == "ookla" and not body["accept_ookla"]:
            raise ValueError("Review and accept Ookla's terms and privacy notice before enabling.")
        if not self.speed_setup_lock.acquire(blocking=False):
            raise OoklaError("Another speed test setup is in progress. Try again shortly.")
        try:
            if provider == "ookla":
                self.ookla.install()
            with self.speed_state_lock:
                if self.speed_running == connection.id:
                    raise OoklaError("Wait for the current speed test to finish before changing settings.")
                self.storage.save_speed_settings(connection.id,{
                    "provider":provider, "automatic":body["automatic"] and provider != "off",
                    "interval":interval, "ookla_accepted":provider == "ookla" and body["accept_ookla"],
                })
        finally:
            self.speed_setup_lock.release()
        return self.speed_info(connection)

    def start_speed(self, connection, manual=False):
        with self.speed_state_lock:
            config = self.speed_config(connection)
            provider = config["provider"]
            if (provider == "off" or (provider == "iperf3" and not connection.speed_host)
                    or (provider == "ookla" and not config["ookla_accepted"])):
                return "disabled"
            if provider == "ookla" and not self.ookla.ready():
                return "setup"
            if self.speed_running is not None:
                return "busy"
            latest = self.storage.latest("speeds", connection.id)
            if manual:
                cooldown = 300 if provider == "ookla" else 30
                if latest and time.time() - latest["ts"] < cooldown:
                    return "cooldown"
            elif not config["automatic"] or (latest and time.time() - latest["ts"] < config["interval"]):
                return "not_due"
            self.speed_running = connection.id
        def work():
            try:
                result = self.ookla.test(connection) if provider == "ookla" else speed_test(connection)
                self.storage.record("speeds", connection.id, {**result,"provider":provider})
            except Exception:
                LOG.exception("Throughput test failed for %s",connection.id)
                self.storage.record("speeds",connection.id,{"provider":provider,"upload_mbps":None,"download_mbps":None,"error":"Speed test failed."})
            finally:
                with self.speed_state_lock:
                    self.speed_running = None
        threading.Thread(target=work, daemon=True).start()
        return "started"

    def loop(self, connection):
        last_ip = self.storage.last_ip(connection.id)
        previous = self.storage.latest("samples", connection.id)
        watch = SignalWatch(self.settings.rsrp_threshold, self.settings.sinr_threshold,
                            self.settings.signal_cooldown) if self.settings.signal_alerts else None
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                current = sample(connection)
                self.storage.record("samples", connection.id, current)
                found = changes(previous, current, last_ip)
                if watch:
                    found += watch.check(current, time.monotonic())
                for kind, message in found:
                    self.storage.event(connection.id, kind, message)
                    notify(self.settings, connection, kind, message)
                last_ip = current["public_ip"] or last_ip
                previous = current
                synchronize(self.storage,connection,current["public_ip"])
                if current["online"]:
                    self.start_speed(connection)
            except Exception:
                LOG.exception("Polling failed for %s", connection.id)
            self.stop.wait(max(1, self.settings.interval - (time.monotonic() - started)))
