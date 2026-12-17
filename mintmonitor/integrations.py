"""Read-only fixed-target diagnostics and Prometheus metrics."""
import math
from urllib.parse import urlsplit
import time
from .probes import ping_details, public_ip, run

def diagnostics(connection):
    start = time.monotonic()
    host = urlsplit(connection.ip_url).hostname
    output = run(["getent","ahostsv4",host],5) or ""
    addresses = sorted({line.split()[0] for line in output.splitlines() if line.split()})
    return {"target":connection.ping_target,"dns_host":host,"resolved_ipv4":addresses[:10],
            **ping_details(connection),"public_ip":public_ip(connection),
            "duration_seconds":round(time.monotonic()-start,2)}

def prometheus(settings,storage):
    lines = ["# Mint Internet metrics; missing readings are omitted."]
    def emit(name, labels, value):
        if isinstance(value,(bool,int,float)) and math.isfinite(value):
            label = ",".join(f'{k}="{str(v).replace(chr(92),chr(92)*2).replace(chr(34),chr(92)+chr(34)).replace(chr(10),chr(92)+"n")}"' for k,v in labels.items())
            lines.append(f"mint_{name}{{{label}}} {float(value):g}")
    for c in settings.connections:
        labels = {"connection":c.id}
        last = storage.latest("samples",c.id)
        if last:
            emit("probe_online",labels,last.get("online"))
            emit("sample_age_seconds",labels,max(0,time.time()-last["ts"]))
            emit("latency_ms",labels,last.get("latency_ms"))
            emit("packet_loss_percent",labels,last.get("packet_loss_percent"))
            emit("rtt_variation_ms",labels,last.get("rtt_variation_ms"))
            for band, data in last.get("gateway",{}).get("signal",{}).items():
                for metric in ("rsrp","rsrq","sinr","rssi","bars"):
                    emit("signal_"+metric,{**labels,"radio":band},data.get(metric))
        emit("availability_24h_percent",labels,storage.uptime(c.id,time.time()-86400)["percent"])
        speed = storage.latest("speeds",c.id) or {}
        for key in ("download_mbps","upload_mbps"): emit(key,labels,speed.get(key))
        if speed.get("provider") == "ookla":
            for key in ("latency_ms","jitter_ms","packet_loss_percent"):
                emit("speedtest_"+key,labels,speed.get(key))
    return "\n".join(lines)+"\n"
