"""Opt-in management of the TMO-G4AR TMI v2 API.

Only configured local gateways are contacted. Credentials, tokens and the
complete AP object (which includes passwords) never leave the server.
"""
import copy
import hashlib
import hmac
import http.client
import ipaddress
import math
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

AP_GET = "/TMI/v1/network/configuration/v2?get=ap"
AP_SET = "/TMI/v1/network/configuration/v2?set=ap"
CLIENTS = "/TMI/v1/network/telemetry?get=clients"
CELL = "/TMI/v1/network/telemetry?get=cell"
REBOOT = "/TMI/v1/gateway/reset?set=reboot"
LOGIN = "/TMI/v1/auth/login"
BANDS = ("2.4ghz", "5.0ghz")
POWER_OPTIONS = (10, 25, 50, 100)  # Dashboard quick presets.
POWER_REFERENCE_OPTIONS = (50, 100)  # Community-reported choices; other settings are experimental.
POWER_MIN, POWER_MAX = 10, 100
BAND_FIELDS = {"2.4ghz": "2.4ghzSsid", "5.0ghz": "5.0ghzSsid"}
LOCAL_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"))
MAX_RESPONSE = 256 * 1024

class ManagementError(Exception):
    def __init__(self, message, status=502, upstream=None):
        super().__init__(message)
        self.status = status
        self.upstream = upstream

def gateway_password(connection, single_tmi):
    key = "MINT_GATEWAY_PASSWORD_" + connection.id.upper().replace("-", "_")
    return os.environ.get(key) or (os.environ.get("MINT_GATEWAY_PASSWORD") if single_tmi else None)

def local_gateway(origin):
    try:
        target = urlsplit(origin)
        address = ipaddress.IPv4Address(target.hostname)
        return target.scheme in ("http", "https") and any(address in net for net in LOCAL_NETWORKS)
    except (TypeError, ValueError):
        return False

def validate_ap(ap):
    """Require the observed v2 shape; never attempt writes on a guessed schema."""
    if not isinstance(ap, dict) or not isinstance(ap.get("ssids"), list) or not 1 <= len(ap["ssids"]) <= 16:
        raise ManagementError("Unsupported gateway Wi-Fi response (expected TMI v2 SSID list).")
    for item in ap["ssids"]:
        if not isinstance(item, dict) or not isinstance(item.get("ssidName"), str):
            raise ManagementError("Unsupported gateway SSID format.")
    return ap

def valid_text(value, label, maximum):
    if (not isinstance(value, str) or not value.strip() or
            any(ord(c) < 32 or 127 <= ord(c) < 160 for c in value)):
        raise ManagementError(f"{label} must contain printable characters.", 400)
    try:
        length = len(value.encode("utf-8"))
    except UnicodeError:
        raise ManagementError(f"{label} contains invalid characters.", 400) from None
    if length > maximum:
        raise ManagementError(f"{label} must be at most {maximum} UTF-8 bytes.", 400)

def radio_power(ap, band):
    """Recognize the community-documented percentage-string field only."""
    radio = ap.get(band)
    value = radio.get("transmissionPower") if isinstance(radio, dict) else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}%", value):
        return value
    return None

def plan_changes(ap, request):
    """Apply only explicit allowlisted changes to a complete fresh AP object."""
    validate_ap(ap)
    if not isinstance(request, dict) or not set(request) <= {"revision", "confirm", "ssids", "radios", "powers"}:
        raise ManagementError("Invalid Wi-Fi update.", 400)
    if request.get("confirm") is not True:
        raise ManagementError("Explicit confirmation is required.", 400)
    ssids, radios = request.get("ssids", []), request.get("radios", {})
    if not isinstance(ssids, list) or not isinstance(radios, dict) or not set(radios) <= set(BANDS):
        raise ManagementError("Invalid SSID or radio changes.", 400)
    powers = request.get("powers", {})
    if not isinstance(powers, dict) or not set(powers) <= set(BANDS):
        raise ManagementError("Invalid radio transmit power changes.", 400)
    updated = copy.deepcopy(ap)
    checks = []
    seen = set()
    for item in ssids:
        if not isinstance(item, dict) or not set(item) <= {"index", "name", "password", "broadcast", "bands"}:
            raise ManagementError("Unknown SSID field.", 400)
        index = item.get("index")
        if type(index) is not int or not 0 <= index < len(ap["ssids"]) or index in seen:
            raise ManagementError("Invalid or duplicate SSID index.", 400)
        seen.add(index)
        original = ap["ssids"][index]
        target = updated["ssids"][index]
        changes = {}
        if "name" in item:
            valid_text(item["name"], "SSID", 32)
            changes["ssidName"] = item["name"]
        if "password" in item:
            password = item["password"]
            if not isinstance(password, str) or not re.fullmatch(r"[ -~]{8,63}", password):
                raise ManagementError("Wi-Fi password must be 8–63 printable ASCII characters.", 400)
            if not isinstance(original.get("wpaKey"), str):
                raise ManagementError("Gateway did not expose a writable Wi-Fi key field.", 400)
            changes["wpaKey"] = password
        if "broadcast" in item:
            if type(item["broadcast"]) is not bool:
                raise ManagementError("Broadcast must be a boolean.", 400)
            changes["isBroadcastEnabled"] = item["broadcast"]
        if "bands" in item:
            bands = item["bands"]
            if (not isinstance(bands, list) or not bands or not all(isinstance(b, str) for b in bands)
                    or not set(bands) <= set(BANDS) or len(set(bands)) != len(bands)):
                raise ManagementError("Select at least one supported Wi-Fi band.", 400)
            for band, field in BAND_FIELDS.items():
                changes[field] = band in bands
        for field, value in changes.items():
            if field not in original or type(original[field]) is not type(value):
                raise ManagementError("This firmware does not expose the requested SSID setting.", 400)
            if target[field] != value:
                target[field] = value
                checks.append(("ssid", index, field, value))
    for band, value in radios.items():
        old = ap.get(band)
        if type(value) is not bool or not isinstance(old, dict) or type(old.get("isRadioEnabled")) is not bool:
            raise ManagementError("This firmware does not expose the requested radio setting.", 400)
        if old["isRadioEnabled"] != value:
            updated[band]["isRadioEnabled"] = value
            checks.append(("radio", band, "isRadioEnabled", value))
    for band, value in powers.items():
        if type(value) is not int or not POWER_MIN <= value <= POWER_MAX:
            raise ManagementError("Wi-Fi transmit power must be an integer from 10 to 100 percent.", 400)
        old = radio_power(ap, band)
        if old is None:
            raise ManagementError("This firmware does not expose a recognized transmit power setting.", 400)
        target = f"{value}%"
        if old != target:
            updated[band]["transmissionPower"] = target
            checks.append(("radio", band, "transmissionPower", target))
    return updated, checks

def matches(ap, checks):
    try:
        return all((ap["ssids"][where] if kind == "ssid" else ap[where])[field] == value
                   for kind, where, field, value in checks)
    except (KeyError, IndexError, TypeError):
        return False

class G4AR:
    def __init__(self, connection, password, lock=None):
        self.connection = connection
        self.password = password
        self.lock = lock or threading.RLock()
        self.token = None
        self.token_until = 0
        self.revision_key = secrets.token_bytes(32)

    def request(self, path, method="GET", body=None, token=None, require_json=True):
        target = urlsplit(self.connection.gateway)
        # Direct http.client connection: no proxy, no redirects, no credential leakage in process arguments.
        cls = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        source = (self.connection.interface, 0) if self.connection.interface else None
        conn = cls(target.hostname, target.port, timeout=8, source_address=source)
        headers = {"Accept":"application/json", "Content-Type":"application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
            response = conn.getresponse()
            if not 200 <= response.status < 300:
                # Upstream error bodies may include passwords or other sensitive settings.
                raise ManagementError("Gateway returned HTTP " + str(response.status) + ".", upstream=response.status)
            data = response.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                raise ManagementError("Gateway response exceeded the allowed size.")
            if require_json:
                try:
                    return json.loads(data)
                except (ValueError, UnicodeError):
                    raise ManagementError("Gateway did not return valid JSON.") from None
            return None
        except (OSError, http.client.HTTPException, ValueError):
            raise ManagementError("Gateway connection failed or timed out.") from None
        finally:
            conn.close()

    def login(self):
        self.token = None
        self.token_until = 0
        try:
            response = self.request(LOGIN, "POST", {"username":"admin","password":self.password})
            auth = response.get("auth", {}) if isinstance(response, dict) else {}
            token = (auth.get("token") if isinstance(auth, dict) else None) or (response.get("token") if isinstance(response, dict) else None)
            if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,8192}={0,2}", token):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ManagementError("Unexpected gateway login response.") from None
        except ManagementError as error:
            if error.upstream in (401, 403):
                raise ManagementError("Gateway login rejected. Check the gateway admin password.", 502, upstream=error.upstream) from None
            raise
        self.token = token
        self.token_until = time.monotonic() + 600

    def authenticated(self, path, method="GET", body=None):
        if not self.token or time.monotonic() >= self.token_until:
            self.login()
        try:
            return self.request(path, method, body, self.token, require_json=method == "GET")
        except ManagementError as error:
            if error.upstream in (401, 403):
                self.token = None
                # Retry reads once after a fresh login; never replay a write automatically.
                if method == "GET":
                    self.login()
                    return self.request(path, token=self.token)
            raise

    def revision(self, ap):
        raw = json.dumps(ap, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        return hmac.new(self.revision_key, raw, hashlib.sha256).hexdigest()

    def summary(self, ap):
        validate_ap(ap)
        rows = []
        for index, item in enumerate(ap["ssids"]):
            rows.append({"index":index, "name":item["ssidName"],
                         "has_password":isinstance(item.get("wpaKey"),str),
                         "broadcast":item.get("isBroadcastEnabled") if type(item.get("isBroadcastEnabled")) is bool else None,
                         "bands":[band for band, field in BAND_FIELDS.items() if item.get(field) is True],
                         "bands_editable":all(type(item.get(field)) is bool for field in BAND_FIELDS.values()),
                         "guest":item.get("guest") is True})
        radios = {band: ap[band]["isRadioEnabled"] for band in BANDS
                  if isinstance(ap.get(band),dict) and type(ap[band].get("isRadioEnabled")) is bool}
        powers = {band: value for band in BANDS if (value := radio_power(ap, band)) is not None}
        return {"revision":self.revision(ap), "ssids":rows, "radios":radios,
                "powers":powers, "power_options":list(POWER_OPTIONS),
                "power_reference_options":list(POWER_REFERENCE_OPTIONS),
                "power_range":{"min":POWER_MIN,"max":POWER_MAX}}

    def wifi(self):
        with self.lock:
            return self.summary(self.authenticated(AP_GET))

    def update(self, request):
        with self.lock:
            current = validate_ap(self.authenticated(AP_GET))
            revision = request.get("revision") if isinstance(request,dict) else None
            if not isinstance(revision,str) or not re.fullmatch(r"[0-9a-f]{64}", revision) or not hmac.compare_digest(self.revision(current),revision):
                raise ManagementError("Wi-Fi configuration changed. Reload before editing.", 409)
            updated, checks = plan_changes(current, request)
            if not checks:
                return {"status":"unchanged", "wifi":self.summary(current)}
            # The complete AP object is posted. Refuse masked/missing keys instead
            # of accidentally replacing working credentials with placeholders.
            for ssid in current["ssids"]:
                key = ssid.get("wpaKey")
                if not isinstance(key,str) or not key or set(key) == {"*"}:
                    raise ManagementError("Gateway returned a missing or masked Wi-Fi key. Cannot safely write the complete configuration.", 409)
            try:
                self.authenticated(AP_SET, "POST", updated)
            except ManagementError as error:
                # A lost response may mean the settings were applied. Do not send a second POST.
                if error.upstream is not None and error.upstream not in (408, 500, 502, 503, 504):
                    raise
            for delay in (1, 2, 3):
                time.sleep(delay)
                try:
                    actual = validate_ap(self.authenticated(AP_GET))
                    if matches(actual, checks):
                        return {"status":"verified", "wifi":self.summary(actual)}
                except ManagementError:
                    self.token = None
            # No automatic rollback: it could overwrite independent changes or disconnect the operator.
            raise ManagementError("Update was sent but could not be verified. Reload over Ethernet before retrying.", 409)

    def clients(self):
        with self.lock:
            payload = self.authenticated(CLIENTS)
        clients = payload.get("clients") if isinstance(payload,dict) else None
        if isinstance(clients,dict) and isinstance(clients.get("clients"),dict):
            clients = clients["clients"]
        if not isinstance(clients,dict):
            raise ManagementError("Unsupported connected-device response.")
        rows = []
        for band in (*BANDS, "ethernet"):
            for client in clients.get(band,[]) if isinstance(clients.get(band),list) else []:
                if isinstance(client,dict):
                    rows.append({"band":band, "name":str(client.get("name") or "Unknown")[:128],
                                 "ipv4":str(client.get("ipv4") or "")[:64],
                                 "connected":client.get("connected") is True})
        return {"clients":rows}

    def cell(self):
        with self.lock:
            payload = self.authenticated(CELL)
        if not isinstance(payload,dict):
            raise ManagementError("Unsupported serving-cell response.")
        data = payload.get("cell", payload)
        if isinstance(data,dict) and isinstance(data.get("cell"),dict):
            data = data["cell"]
        if not isinstance(data,dict):
            raise ManagementError("Unsupported serving-cell response.")
        result = {}
        allowed = ("cid","eNBID","gNBID","pci","tac","arfcn","earfcn","nrarfcn","rsrp","rsrq","sinr","rssi","bars","band","bands")
        for key in ("4g","5g","lte","nr"):
            row = data.get(key)
            if isinstance(row,dict):
                result[key] = {field:row[field] for field in allowed if field in row and (
                    (isinstance(row[field],str) and len(row[field])<=100 or isinstance(row[field],(int,float)) and not isinstance(row[field],bool) and math.isfinite(row[field])) or
                    field=="bands" and isinstance(row[field],list) and len(row[field])<=16 and all(isinstance(x,str) and len(x)<=20 for x in row[field]))}
        if not result:
            raise ManagementError("Firmware returned no recognized serving-cell details.")
        return {"cells":result}

    def reboot(self, body):
        if body != {"confirm":True,"action":"reboot"} or body.get("confirm") is not True:
            raise ManagementError("Explicit reboot confirmation is required.",400)
        with self.lock:
            try:
                self.authenticated(REBOOT,"POST")
            except ManagementError as error:
                if error.upstream is not None:
                    raise
                return {"status":"unverified", "message":"Reboot request may have been accepted. Check gateway availability."}
        return {"status":"accepted", "message":"Gateway accepted reboot request. Connectivity may be interrupted."}

def managers_for(connections, saved=None):
    candidates = [c for c in connections if c.adapter == "tmi"]
    locks = {}
    result = {}
    for c in candidates:
        entry = (saved or {}).get(c.id)
        if isinstance(entry,dict):
            # Never transmit a stored password to a changed gateway origin.
            password = entry.get("password") if entry.get("gateway")==c.gateway else None
        else:
            password = gateway_password(c,len(candidates)==1)
        if password and local_gateway(c.gateway):
            lock = locks.setdefault(c.gateway,threading.RLock())
            result[c.id] = G4AR(c,password,lock)
    return result
