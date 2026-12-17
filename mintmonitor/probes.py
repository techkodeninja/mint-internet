"""Read-only gateway adapters and bounded external network probes."""
import ipaddress
import json
import math
import os
import re
import subprocess

def run(args, timeout):
    try:
        result = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout,
                                env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None

def curl(url, source=None, timeout=8, max_bytes=65536):
    args = ["curl", "-q", "--silent", "--fail", "--noproxy", "*", "--proto", "=http,https",
            "--connect-timeout", "3", "--max-time", str(timeout), "--max-filesize", str(max_bytes), "-4"]
    if source:
        args += ["--interface", source]
    return run(args + ["--", url], timeout + 2)

def ping_details(connection):
    args = ["ping", "-4", "-n", "-c", "3", "-W", "2", "-w", "7"]
    if connection.interface:
        args += ["-I", connection.interface]
    result = {"latency_ms":None,"packet_loss_percent":None,"rtt_variation_ms":None}
    try:
        proc = subprocess.run(args + ["--",connection.ping_target], capture_output=True,text=True,
                              errors="replace",timeout=9,env={**os.environ,"LC_ALL":"C"})
        if proc.returncode not in (0,1):return result
    except (OSError,subprocess.TimeoutExpired):return result
    loss = re.search(r"([\d.]+)% packet loss",proc.stdout)
    rtt = re.search(r"= [\d.]+/([\d.]+)/[\d.]+/([\d.]+)",proc.stdout)
    if loss:result["packet_loss_percent"]=float(loss.group(1))
    if rtt:result.update(latency_ms=float(rtt.group(1)),rtt_variation_ms=float(rtt.group(2)))
    return result

def ping(connection):
    return ping_details(connection)["latency_ms"]

def public_ip(connection):
    output = curl(connection.ip_url, connection.interface, max_bytes=128)
    if output:
        try:
            ip = ipaddress.ip_address(output.strip())
            return str(ip) if ip.version == 4 and ip.is_global else None
        except ValueError:
            pass
    return None

def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None

def safe_text(value):
    return value[:100] if isinstance(value, str) else None

def normalize_tmi(payload):
    """Allowlist only non-secret telemetry, never persist the raw gateway response."""
    if not isinstance(payload, dict) or not isinstance(payload.get("signal"), dict):
        return None
    signal = {}
    for band in ("4g", "5g"):
        info = payload["signal"].get(band)
        if not isinstance(info, dict):
            continue
        entry = {key: number(info.get(key)) for key in ("rsrp", "rsrq", "rssi", "sinr", "bars", "pci")}
        bands = info.get("bands")
        entry["bands"] = [b[:20] for b in bands[:16] if isinstance(b, str)] if isinstance(bands, list) else []
        signal[band] = entry
    if not signal:
        return None
    device = payload.get("device")
    device = device if isinstance(device, dict) else {}
    time = payload.get("time")
    time = time if isinstance(time, dict) else {}
    return {"signal": signal, "model": safe_text(device.get("model")),
            "firmware": safe_text(device.get("softwareVersion")),
            "uptime_seconds": number(time.get("upTime"))}

class NoGateway:
    def read(self, connection):
        return {"status": "disabled"}

class TmiGateway:
    def read(self, connection):
        for query in ("all", "signal"):
            output = curl(f"{connection.gateway}/TMI/v1/gateway?get={query}", connection.interface)
            if not output:
                continue
            try:
                normalized = normalize_tmi(json.loads(output))
            except (ValueError, TypeError):
                continue
            if normalized:
                return {"status": "available", **normalized}
        return {"status": "unavailable"}

ADAPTERS = {"tmi": TmiGateway(), "none": NoGateway()}

def speed_test(connection):
    """Opt-in iperf3 to an operator-controlled server. Run sequentially, not at line rate by default."""
    results = {}
    for direction, name in (([], "upload_mbps"), (["-R"], "download_mbps")):
        args = ["iperf3", "-4", "-c", connection.speed_host, "-p", str(connection.speed_port),
                "-t", str(connection.speed_seconds), "-b", f"{connection.speed_bitrate}M", "-J"]
        if connection.interface:
            args += ["-B", connection.interface]
        raw = run(args + direction, connection.speed_seconds + 15)
        try:
            info = json.loads(raw or "{}")
            bps = number(info["end"]["sum_received"]["bits_per_second"]) if not info.get("error") else None
            results[name] = round(bps / 1_000_000, 2) if bps is not None and bps >= 0 else None
        except (KeyError, TypeError, ValueError):
            results[name] = None
    return results

def sample(connection):
    details = ping_details(connection)
    latency = details["latency_ms"]
    ip = public_ip(connection)
    gateway = ADAPTERS[connection.adapter].read(connection)
    return {"online": latency is not None or ip is not None, **details,
            "public_ip": ip, "gateway": gateway}
