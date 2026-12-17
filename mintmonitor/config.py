"""Administrator-owned configuration. No network targets are accepted via HTTP."""
import ipaddress
import json
import os
import re
import secrets
import sys
from .credentials import Credentials, load_dotenv
from .ddns import parse_ddns
from .g4ar import local_gateway
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

def integer(value, name, low, high):
    if isinstance(value, bool):
        raise ValueError(f"{name}: expected integer")
    try:
        number = int(value)
    except (ValueError, TypeError):
        raise ValueError(f"{name}: expected integer") from None
    if number < low or number > high or str(number) != str(value):
        raise ValueError(f"{name}: expected integer between {low} and {high}")
    return number

def url(value, name, schemes=("https",), origin=False):
    if not isinstance(value, str):
        raise ValueError(f"{name}: expected URL")
    parsed = urlsplit(value)
    if parsed.scheme not in schemes or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError(f"{name}: invalid URL")
    if origin and (parsed.path not in ("", "/") or parsed.query):
        raise ValueError(f"{name}: expected an origin without path or query")
    return value.rstrip("/") if origin else value

def host(value, name):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]{0,252}", value):
        raise ValueError(f"{name}: invalid host")
    return value

@dataclass(frozen=True)
class Connection:
    id: str
    name: str
    gateway: str | None
    adapter: str
    ping_target: str
    ip_url: str
    interface: str | None
    speed_host: str | None
    speed_port: int
    speed_interval: int
    speed_seconds: int
    speed_bitrate: int
    ddns: dict | None = None

    @classmethod
    def parse(cls, data):
        ident = data.get("id", "")
        if not isinstance(ident, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", ident):
            raise ValueError("connection id must be a lowercase slug")
        name = data.get("name", ident)
        if not isinstance(name, str) or not 1 <= len(name) <= 80:
            raise ValueError("invalid connection name")
        adapter = data.get("adapter", "tmi")
        if adapter not in ("tmi", "none"):
            raise ValueError("adapter must be tmi or none")
        gateway = data.get("gateway", "http://192.168.12.1") if adapter == "tmi" else None
        if gateway is not None:
            gateway = url(gateway, "gateway", ("http", "https"), origin=True)
        if adapter == "tmi" and not gateway:
            raise ValueError("tmi adapter needs a gateway origin")
        interface = data.get("interface")
        if interface is not None:
            # Source IPv4 address, rather than a device name, also works with iperf3.
            interface = str(ipaddress.IPv4Address(interface))
        speed_host = data.get("speed_host")
        return cls(ident, name, gateway, adapter,
                   host(data.get("ping_target", "1.1.1.1"), "ping_target"),
                   url(data.get("ip_url", "https://api.ipify.org"), "ip_url"),
                   interface, host(speed_host, "speed_host") if speed_host else None,
                   integer(data.get("speed_port", 5201), "speed_port", 1, 65535),
                   integer(data.get("speed_interval", 3600), "speed_interval", 300, 86400),
                   integer(data.get("speed_seconds", 5), "speed_seconds", 1, 15),
                   integer(data.get("speed_bitrate", 100), "speed_bitrate Mbps", 1, 2000),
                   parse_ddns(data.get("ddns")))

@dataclass(frozen=True)
class Settings:
    connections: tuple
    db: str
    interval: int
    retention: int
    bind: str
    port: int
    username: str
    password: str
    token: str
    webhook: str | None
    discord: str | None
    telegram_token: str
    telegram_chat: str
    credential_path: str | None = None
    password_hash: str | None = None
    bootstrap: bool = False
    secure_cookie: bool = False
    auth_gateway: str | None = None
    signal_alerts: bool = False
    rsrp_threshold: int = -110
    sinr_threshold: int = 0
    signal_cooldown: int = 5

    @classmethod
    def load(cls):
        load_dotenv()
        path = os.environ.get("MINT_CONFIG") or ("config.json" if Path("config.json").is_file() else None)
        raw = json.loads(Path(path).read_text()) if path else {"connections": [{"id": "home", "name": "Home internet"}]}
        entries = raw.get("connections", [])
        if not isinstance(entries, list) or not 1 <= len(entries) <= 16:
            raise ValueError("configure 1 to 16 connections")
        connections = tuple(Connection.parse(entry) for entry in entries)
        if len({c.id for c in connections}) != len(connections):
            raise ValueError("connection ids must be unique")
        db = os.environ.get("MINT_DB", "data/monitor.sqlite3")
        credential_path = os.environ.get("MINT_CREDENTIAL_FILE", str(Path(db).parent / "credentials.json"))
        saved = Credentials(credential_path).read()
        saved_hash = saved.get("dashboard_hash")
        password = os.environ.get("MINT_PASSWORD", "")
        tmi = [c for c in connections if c.adapter == "tmi"]
        gateway_available = len(tmi) == 1 and local_gateway(tmi[0].gateway)
        # Preserve existing separate-password installations unless explicitly switched.
        default_mode = "gateway" if gateway_available and not (saved_hash or password) else "dashboard"
        mode = raw.get("auth_mode", default_mode)
        if mode not in ("gateway", "dashboard"):
            raise ValueError("auth_mode must be gateway or dashboard")
        auth_gateway = None
        if mode == "gateway":
            if not gateway_available:
                raise ValueError("gateway auth_mode requires exactly one TMI gateway with a literal local IPv4 address")
            auth_gateway = tmi[0].id
            password, saved_hash = "", None
        elif saved_hash is not None and (not isinstance(saved_hash,str) or not re.fullmatch(r"[0-9a-f]{32}:[0-9a-f]{64}",saved_hash)):
            raise ValueError("Invalid dashboard password hash in credential file")
        bootstrap = False
        if not auth_gateway and not saved_hash and len(password) < 12:
            if not password and sys.stdin.isatty() and os.environ.get("MINT_BIND", "127.0.0.1") == "127.0.0.1":
                password = secrets.token_urlsafe(24)
                bootstrap = True
            else:
                raise ValueError("set MINT_PASSWORD to a strong password of at least 12 characters, or launch interactively on localhost for first-run setup")
        token = os.environ.get("MINT_API_TOKEN", "")
        if token and len(token) < 24:
            raise ValueError("MINT_API_TOKEN must be at least 24 characters")
        username = "admin" if auth_gateway else os.environ.get("MINT_USERNAME", "admin")
        if ":" in username or not username:
            raise ValueError("invalid username")
        secure_cookie = os.environ.get("MINT_SECURE_COOKIE","0")
        if secure_cookie not in ("0","1"):
            raise ValueError("MINT_SECURE_COOKIE must be 0 or 1")
        signal_alerts = os.environ.get("MINT_SIGNAL_ALERTS") or "0"
        if signal_alerts not in ("0","1"):
            raise ValueError("MINT_SIGNAL_ALERTS must be 0 or 1")
        rsrp = integer(os.environ.get("MINT_RSRP_THRESHOLD") or "-110", "MINT_RSRP_THRESHOLD", -140, -40)
        sinr = integer(os.environ.get("MINT_SINR_THRESHOLD") or "0", "MINT_SINR_THRESHOLD", -20, 40)
        cooldown = integer(os.environ.get("MINT_SIGNAL_COOLDOWN") or "5", "MINT_SIGNAL_COOLDOWN", 0, 1440)
        webhook = os.environ.get("MINT_WEBHOOK_URL")
        discord = os.environ.get("MINT_DISCORD_WEBHOOK")
        return cls(connections, db,
                   integer(raw.get("interval", 60), "interval", 15, 3600),
                   integer(raw.get("retention_days", 30), "retention_days", 1, 365),
                   os.environ.get("MINT_BIND", "127.0.0.1"),
                   integer(os.environ.get("MINT_PORT", "8080"), "port", 1, 65535),
                   username, password, token, url(webhook, "webhook") if webhook else None,
                   url(discord, "discord webhook") if discord else None,
                   os.environ.get("MINT_TELEGRAM_TOKEN", ""), os.environ.get("MINT_TELEGRAM_CHAT", ""),
                   credential_path, saved_hash, bootstrap, secure_cookie == "1", auth_gateway,
                   signal_alerts == "1", rsrp, sinr, cooldown)
