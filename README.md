# Mint Internet

A small, self-hosted monitor for Mint Home MINTernet, T-Mobile Home Internet, and ordinary internet connections. It provides a private dashboard, versioned read-only REST API, SQLite history, ICMP latency and 5G/LTE telemetry, optional throughput tests, and notifications.

This is an independent project, not an official Mint Mobile or T-Mobile product. The gateway API is unofficial and firmware-dependent. No subscriber-account API, billing, credentials, SIM identifiers, or gateway write operations are implemented.

## Features

- Online/offline probe status, public IPv4, average latency, and sample-based 24-hour availability.
- Read-only local TMI gateway adapter. Shows available 4G/5G bands, signal metrics (RSRP, RSRQ, SINR, RSSI), bars, PCI, model/firmware and gateway uptime when returned.
- Connection selector; independent connection history and event logs.
- Time-windowed latency, 5G RSRP, and upload/download graphs.
- Scheduled, rate-limited iperf3 throughput tests (disabled by default).
- Outage, recovery, and public IP change alerts via generic webhooks, Discord, or Telegram.
- Password-protected dashboard and HTTP Basic or optional Bearer token API authentication.
- Persistent SQLite storage and configurable retention.
- Docker Compose deployment without third-party Python packages.

## Quick start (Docker / Proxmox / Coolify)

Run the monitor on a Linux machine, VM, or container with access to the gateway LAN and the internet. It does not need to run on the gateway.

```bash
git clone https://github.com/techkodeninja/mint-internet.git
cd mint-internet
cp .env.example .env
cp config.example.json config.json
# Generate a unique secret and paste it into MINT_PASSWORD in .env:
openssl rand -hex 24
chmod 600 .env
# Edit config.json if your gateway is not 192.168.12.1.
docker compose up -d --build
docker compose logs -f
```

Visit **http://127.0.0.1:8080** and sign in as `admin` with your configured password. The first sample may take several seconds. Docker Compose binds to localhost by default. From another machine, use an SSH tunnel:

```bash
ssh -L 8080:127.0.0.1:8080 user@monitor-host
```

For Coolify, deploy the repository as a Docker Compose application, provide the environment variables in Coolify, and arrange for the example configuration to be copied to a persistent, mounted configuration file named `config.json` before deployment. Route the internal port 8080 through an HTTPS reverse proxy, restrict access to your private network/VPN, and keep authentication enabled. The default host port mapping is loopback only; change `MINT_PUBLISH` to a private host IP if appropriate for your reverse proxy. Do not publish the gateway itself. HTTP Basic credentials and telemetry are not encrypted on plain HTTP: use HTTPS or a trusted local encrypted tunnel. Do not expose the service directly to the public internet.

Data is stored in the `mint-data` named volume; do not remove it unless you intend to delete history. Back up using SQLite's online backup facility or stop the container before copying the volume. Upgrade with `git pull && docker compose up -d --build`.

## Configuration

The configuration file is trusted operator input, read at startup; restart after editing it. Secrets belong in environment variables, never in the tracked configuration. Start with [config.example.json](config.example.json).

| Field | Default / description |
| --- | --- |
| `interval` | 60 seconds; 15–3600 |
| `retention_days` | 30 days; 1–365 |
| `connections[].id` | Unique lowercase slug |
| `connections[].name` | Display name |
| `connections[].adapter` | `tmi` (probe gateway) or `none` (generic monitor) |
| `connections[].gateway` | `http://192.168.12.1`; gateway origin, no credentials/path |
| `connections[].ping_target` | `1.1.1.1`; reachable IPv4 host |
| `connections[].ip_url` | `https://api.ipify.org`; HTTPS endpoint returning only IPv4 |
| `connections[].interface` | Optional local source IPv4 address; not an interface name |
| `connections[].speed_host` | Optional operator-owned iperf3 server; null disables testing |
| `connections[].speed_port` | 5201 |
| `connections[].speed_interval` | 3600 seconds; 300–86400 |
| `connections[].speed_seconds` | 5 seconds per direction; 1–15 |
| `connections[].speed_bitrate` | 100 Mbps target per direction; 1–2000 |

Set `MINT_PASSWORD` (minimum 12 characters; use a strong randomly generated secret), `MINT_USERNAME` (default admin), and optionally `MINT_API_TOKEN` (minimum 24 characters). Other runtime settings: `MINT_CONFIG`, `MINT_DB`, `MINT_BIND` (native default 127.0.0.1), and `MINT_PORT` (default 8080).

### Multiple internet connections / UniFi dual WAN

Add one entry per link, with unique IDs and gateway origins. Each connection is polled separately. **The monitor must actually route each probe through its intended WAN.** A connection name or target gateway IP alone does not select an internet path. For instance, use separate local source IPv4 addresses with policy-based routing, or deploy one instance per WAN/VLAN. Source binding applies to ping, HTTP and iperf3. In Docker bridge mode the source address must exist in the container; for dedicated source IPs, configure a suitable macvlan/ipvlan network, host networking with equivalent security settings, or separate VMs. If two gateways share 192.168.12.1, isolate them in different routing domains or run separate instances. Default-route failover can otherwise make both monitors report the surviving WAN.

### Gateway compatibility

The TMI adapter attempts unauthenticated GET requests to:

```text
/TMI/v1/gateway?get=all
/TMI/v1/gateway?get=signal
```

Only allowlisted non-secret telemetry is stored. If a gateway returns an unsupported payload, requires a login, or cannot be reached, its status is unavailable; external connectivity probes continue independently. Test from the machine that will run the monitor:

```bash
curl --fail --max-time 8 'http://192.168.12.1/TMI/v1/gateway?get=signal'
```

Do not share raw gateway output publicly; it may contain sensitive identifiers. Mint's actual model and firmware have not been tested against this application. The TMI format is based on publicly documented community observations (see references); the adapter may need to be extended once the gateway model and a redacted example response are known. A generic `none` adapter works without proprietary telemetry. Reboot, Wi-Fi changes, cloud account login, and firmware adjustments are intentionally excluded.

### Scheduled speed tests

Install iperf3 on a server you own or have permission to use and start a server:

```bash
iperf3 -s -p 5201
```

Restrict TCP 5201 to the intended clients using your firewall or VPN. Never leave an unrestricted bandwidth-test service open to the internet. Set the connection's `speed_host` and optional `speed_port` in config.json. The service starts a bounded forward test and reverse test when online and due, with only one connection running a speed test at a time. These are **endpoint-to-endpoint TCP throughput measurements**, not a maximum-speed ISP certification. The target bitrate controls bandwidth usage (at defaults, roughly 125 MB total payload for both directions if the rate is reached, plus overhead). Raise the bitrate/duration only with consideration for your available bandwidth and data limits. Failed tests are stored as missing values. The latest and historical results are visible in the dashboard and API.

### Alerts

All alerts are disabled until configured. Set any combination of:

- `MINT_WEBHOOK_URL`: receives JSON with `connection`, `event`, and `message`.
- `MINT_DISCORD_WEBHOOK`: incoming Discord webhook URL.
- `MINT_TELEGRAM_TOKEN` and `MINT_TELEGRAM_CHAT`: Telegram bot token and chat ID.

Event kinds: `outage`, `recovered`, `ip_changed`. Notifications are sent once per detected transition, without the actual IP address in alert text. They are best-effort: failures are logged without secrets, and they are not queued or retried. The event log remains available locally. Alert delivery requires working internet routing from the monitor; an alert during a total outage may fail. A single failed sample can trigger a transition, so tune the interval and probe targets accordingly.

## API

The read-only API returns JSON. Times are Unix seconds (UTC); numbers with unavailable measurements are null. Authenticate using HTTP Basic, or configure `MINT_API_TOKEN` and pass `Authorization: Bearer <token>`. Avoid putting credentials in command history or URLs. For example, from the monitor host:

```bash
# curl prompts for the dashboard password.
curl -u admin http://127.0.0.1:8080/api/v1/connections
curl -u admin 'http://127.0.0.1:8080/api/v1/connections/mint/history?hours=6&limit=500'
```

| GET endpoint | Result |
| --- | --- |
| `/healthz` | Unauthenticated process liveness only |
| `/api/v1/connections` | Configured links and current snapshots |
| `/api/v1/connections/{id}/status` | Latest sample, freshness, 24h availability and latest speed test |
| `/api/v1/connections/{id}/history` | Samples, oldest-to-newest within requested window, newest limited set |
| `/api/v1/connections/{id}/speeds` | Throughput test history |
| `/api/v1/connections/{id}/events` | Recent events (newest first) |

History and speeds accept `hours` (1–8760; default 24) and `limit` (1–10000; default 1000). Events accepts `limit` up to 1000. All other application endpoints require authentication. The API never accepts a user-supplied network target or arbitrary gateway command.

Example status fields (illustrative):

```json
{
  "id": "mint",
  "name": "Mint Home Internet",
  "stale": false,
  "latest": {
    "ts": 1780000000,
    "online": true,
    "latency_ms": 21.4,
    "public_ip": "203.0.113.7",
    "gateway": {"status": "available", "signal": {"5g": {"rsrp": -93, "sinr": 18, "bands": ["n41"]}}}
  },
  "uptime_24h": {"samples": 1440, "percent": 99.93}
}
```

Availability is the fraction of recorded samples for which ping or HTTPS public-IP lookup succeeded, not elapsed-time SLA uptime. Both probes failing means they are unreachable, not proof that the ISP is down. A stale sample indicates monitoring delays or failure. IPv4 is used by default; IPv6-only access is not yet supported. Gateway telemetry can be unavailable independently of internet connectivity. External IP lookup sees the observed egress address, which may be shared behind CGNAT. Missing samples are not counted as outages; a stopped monitor creates gaps. Public IP addresses and connection history are private telemetry.

## Run without Docker

Docker is optional. Python 3.12+, SQLite (bundled with typical Python distributions), curl, Linux iputils-ping and optional iperf3 are required. On a Debian/Ubuntu release providing Python 3.12 or newer:

```bash
sudo apt update
sudo apt install python3 curl iputils-ping iperf3 git
python3 --version
git clone https://github.com/techkodeninja/mint-internet.git
cd mint-internet
```

No pip install, Node.js runtime, or database server is necessary.

```bash
cp config.example.json config.json
export MINT_CONFIG="$PWD/config.json"
read -rsp "Dashboard password: " MINT_PASSWORD; export MINT_PASSWORD
python3 -m mintmonitor
```

Open http://127.0.0.1:8080 (or use the SSH tunnel described above). The native default database is `data/monitor.sqlite3`.

For a persistent systemd installation, install the code under `/opt/mint-internet`, create a dedicated non-login system user, make `/var/lib/mint-internet` writable by that user, copy `config.example.json` to `/etc/mint-internet/config.json`, and use the example unit in [deploy/mint-internet.service](deploy/mint-internet.service). Set `MINT_PASSWORD` and any optional notification settings in a root-owned mode-0600 file at `/etc/mint-internet/environment`. Use `sudo systemctl daemon-reload && sudo systemctl enable --now mint-internet` after installing the unit in `/etc/systemd/system/`. The service binds to localhost; use HTTPS or an SSH tunnel for remote access.

## Development and tests

```bash
python3 -m unittest discover -s tests -v
node --check mintmonitor/static/app.js
```

The tests cover configuration validation, gateway parsing/fallback, sensitive-field filtering, probe behavior, database/history/retention, transitions, and HTTP authentication and read-only routes. The GitHub Actions workflow also builds and smoke-tests Docker. The unit tests use simulated telemetry and do not require your hardware or internet connection.

## References

- [Mint Home MINTernet setup](https://www.mintmobile.com/5g-home-internet/support/)
- [HINT Control](https://github.com/zacharee/ArcadyanKVD21Control)
- [Community documentation for T-Mobile G4AR local API](https://github.com/joaovorocha/tmobile-g4ar-local-api)
- [iperf3 documentation](https://software.es.net/iperf/)
