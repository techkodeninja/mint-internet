# Mint Internet

A small, self-hosted monitor for Mint Home MINTernet, T-Mobile Home Internet, and ordinary internet connections. It provides a private dashboard, versioned REST API, SQLite history, ICMP latency and 5G/LTE telemetry, optional throughput tests, and notifications.

This is an independent project, not an official Mint Mobile or T-Mobile product. The gateway API is unofficial and firmware-dependent. Subscriber-account management, billing, SIM identifiers, and firmware updates are not implemented. Optional TMO-G4AR management uses only the configured local gateway admin credentials.

## Features

- Web-based username/password login, sign out, and revocable browser sessions; first-run setup on interactive localhost with a permanent salted PBKDF2 password hash.
- Automatic literal `.env` and local `config.json` loading; verified per-gateway administrator credentials saved from Settings.
- On-demand Ookla or iperf3 internet speed tests and browser-to-monitor throughput tests, packet loss and RTT variation.
- Read-only serving-cell details, fixed-target diagnostics, multi-link overview and light/dark themes.
- Prometheus metrics and opt-in No-IP/Cloudflare IPv4 DDNS.

- Online/offline probe status, public IPv4, average latency, and sample-based 24-hour availability.
- Local TMI monitoring adapter. Shows available 4G/5G bands, signal metrics (RSRP, RSRQ, SINR, RSSI), bars, PCI, model/firmware and gateway uptime when returned.
- Optional TMO-G4AR administration: edit existing SSIDs/passwords/broadcast and band assignment, toggle supported radios, adjust exposed Wi-Fi radio transmit power, view connected devices, and request a reboot.
- Connection selector; independent connection history and event logs.
- Time-windowed latency, 5G RSRP, and upload/download graphs.
- Guided Ookla CLI setup and per-connection automatic speed test scheduling; optional rate-limited iperf3 (disabled by default unless configured).
- Outage, recovery, and public IP change alerts via generic webhooks, Discord, or Telegram.
- Gateway-admin sign-in with cookie sessions; optional separate dashboard password and explicit HTTP Basic or read-only Bearer token API authentication.
- Persistent SQLite storage and configurable retention.
- Docker Compose deployment without third-party Python packages.

## Quick start (Docker / Proxmox / Coolify)

Run the monitor on a Linux machine, VM, or container with access to the gateway LAN and the internet. It does not need to run on the gateway.

```bash
git clone https://github.com/techkodeninja/mint-internet.git
cd mint-internet
cp .env.example .env
cp config.example.json config.json
chmod 600 .env
# Edit config.json if your gateway is not 192.168.12.1.
docker compose up -d --build
docker compose logs -f
```

Visit **http://127.0.0.1:8080** and sign in as `admin` with your Mint/T-Mobile gateway **admin** password (not its Wi-Fi password). No password environment variables are required in gateway mode. The first sample may take several seconds. Docker Compose binds to localhost by default. From another machine, use an SSH tunnel:

```bash
ssh -L 8080:127.0.0.1:8080 user@monitor-host
```

For Coolify, deploy the repository as a Docker Compose application, provide the environment variables in Coolify, and arrange for the example configuration to be copied to a persistent, mounted configuration file named `config.json` before deployment. Route the internal port 8080 through an HTTPS reverse proxy, restrict access to your private network/VPN, and keep authentication enabled. The default host port mapping is loopback only; change `MINT_PUBLISH` to a private host IP if appropriate for your reverse proxy. Do not publish the gateway itself. HTTP Basic credentials and telemetry are not encrypted on plain HTTP: use HTTPS or a trusted local encrypted tunnel. Do not expose the service directly to the public internet.

Data is stored in the `mint-data` named volume; do not remove it unless you intend to delete history. Back up using SQLite's online backup facility or stop the container before copying the volume. Upgrade with `git pull && docker compose up -d --build`.

## Configuration

The configuration file is trusted operator input, read at startup; restart after editing it. Secrets belong in environment variables, never in the tracked configuration. Start with [config.example.json](config.example.json).

| Field | Default / description |
| --- | --- |
| `auth_mode` | `gateway` (one local TMI gateway; example default) or `dashboard` (independent password). Omitted: preserve existing independent credentials if present; otherwise use gateway mode when eligible. |
| `interval` | 60 seconds; 15–3600 |
| `retention_days` | 30 days; 1–365 |
| `connections[].id` | Unique lowercase slug |
| `connections[].name` | Display name |
| `connections[].adapter` | `tmi` (probe gateway) or `none` (generic monitor) |
| `connections[].gateway` | `http://192.168.12.1`; gateway origin, no credentials/path |
| `connections[].ping_target` | `1.1.1.1`; reachable IPv4 host |
| `connections[].ip_url` | `https://api.ipify.org`; HTTPS endpoint returning only IPv4 |
| `connections[].interface` | Optional local source IPv4 address; not an interface name |
| `connections[].speed_host` | Optional operator-owned iperf3 server; null disables iperf3 (Ookla is configured in the dashboard) |
| `connections[].speed_port` | 5201 |
| `connections[].speed_interval` | 3600 seconds; 300–86400 |
| `connections[].speed_seconds` | 5 seconds per direction; 1–15 |
| `connections[].speed_bitrate` | 100 Mbps target per direction; 1–2000 |

Only in separate dashboard mode, set `MINT_PASSWORD` (minimum 12 characters; use a strong randomly generated secret) and optionally `MINT_USERNAME` (default admin). In either mode, optionally set `MINT_API_TOKEN` (minimum 24 characters). Other runtime settings: `MINT_CONFIG`, `MINT_DB`, `MINT_BIND` (native default 127.0.0.1), and `MINT_PORT` (default 8080). Set `MINT_SECURE_COOKIE=1` for HTTPS-only deployments (including reverse proxies); the default 0 allows native HTTP localhost/SSH-tunnel access.

### Multiple internet connections / dual WAN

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

Do not share raw gateway output publicly; it may contain sensitive identifiers. The generic TMI format is based on community observations (see references). A generic `none` adapter works without proprietary telemetry. Optional management targets TMO-G4AR v2 firmware; it has been tested against a simulated gateway, not physical Mint/T-Mobile hardware.

### TMO-G4AR Wi-Fi and gateway administration

By default gateway administration is **disabled**. The gateway account is separate from the dashboard login and Wi-Fi password. Use the current **gateway admin password** (typically printed on the device label unless you changed it). Only enable management for trusted LAN gateways you own/administer, and connect the monitor by Ethernet so Wi-Fi changes cannot cut off management access.

For a native Linux launch, you can now simply run:

```bash
cp -n config.example.json config.json
python3 -m mintmonitor
```

### Gateway sign-in (recommended for a single Mint gateway)

The example config enables `"auth_mode": "gateway"`. To switch an existing installation, add that top-level key to your own `config.json` (keep all your existing connections and data), then restart. Use `admin` and the actual gateway admin password on the web login screen. Neither `MINT_PASSWORD` nor `MINT_GATEWAY_PASSWORD` is needed; old dashboard credentials are ignored in this mode. The gateway verifies the password live, and management becomes available immediately after a successful login. The entered gateway password is retained in the monitor's process memory for management, not written to disk by this login flow. Restarting requires sign-in again. Change the admin password on the gateway itself and sign out/in to refresh the credential. If the gateway is unreachable or does not support the TMI login API, new sign-ins fail closed; use separate dashboard mode if you need to monitor during gateway outages. Previously issued local sessions remain valid until expiry, logout, restart or successful login with a changed gateway password. Restrict dashboard access to localhost, a trusted LAN or an encrypted VPN/reverse proxy. Never expose gateway credentials on an untrusted plain HTTP connection.

### Separate dashboard sign-in (optional)

Set `"auth_mode": "dashboard"` for multiple gateways, generic monitoring, or an independent dashboard password. If you omit `auth_mode`, the application preserves legacy configured or saved dashboard credentials; otherwise a single eligible local TMI gateway defaults to gateway login. With separate dashboard mode, a first interactive localhost launch without a password prints a temporary randomly generated password. Sign in and save a permanent password in Settings; headless or non-loopback startup needs `MINT_PASSWORD` or a saved dashboard hash. Connect a TMI gateway in **Settings → Connect and save**, or supply its management password through the environment. A protected mode-0600 `data/credentials.json` stores the salted dashboard hash and any explicitly saved gateway credentials (recoverable, not encrypted at rest). Saved credentials override startup environment values in separate dashboard mode. Never share this file. Switching to gateway mode does not delete existing saved credentials; they are ignored for the login gateway.

### Web login and sessions

Open the dashboard URL in a browser. The dedicated login page identifies the credential required by the selected authentication mode. There is a **Sign out** button in the navigation. Sessions are random opaque, HttpOnly, SameSite=Strict cookies; the server tracks them in memory, expires inactive sessions after an hour and all sessions after 12 hours, and revokes the relevant session on sign-out. Dashboard polling counts as activity. The login and Basic API password attempts are rate-limited (eight concurrent/failed attempts per peer per minute, with an overall limit of 60); a reverse proxy may cause multiple clients to share the same peer limit. Basic API requests in gateway mode verify the password live; prefer a monitoring-only API token for frequent polling.

For a reverse proxy such as Nginx Proxy Manager, use HTTPS and set `MINT_SECURE_COOKIE=1` so the browser sends session cookies only over HTTPS. Stop using HTTP on untrusted LANs or across the internet; without TLS credentials and cookies are not protected in transit. The native loopback-only HTTP interface remains available by default for local use or SSH tunneling. Deploy separate instances on separate hostnames if possible, because cookies are scoped to hostnames, not ports.

Optionally use a mode-0600 `.env` for native Linux; the application reads literal assignments automatically without executing shell syntax. Existing environment values override `.env` settings, and `config.json` is detected automatically when `MINT_CONFIG` is omitted. Only for separate dashboard mode, a shell launch can use environment variables:

```bash
export MINT_CONFIG="$PWD/config.json"
read -rsp "Dashboard password: " MINT_PASSWORD; echo; export MINT_PASSWORD
read -rsp "Gateway admin password: " MINT_GATEWAY_PASSWORD; echo; export MINT_GATEWAY_PASSWORD
python3 -m mintmonitor
```

Open the dashboard using HTTPS or an encrypted SSH tunnel, sign in, then select **Gateway settings → Load Wi-Fi settings**. Edit the existing SSID, optionally enter a new Wi-Fi password (leave blank to keep the current one), change broadcast/band options or supported radio state, then click **Apply Wi-Fi changes** and confirm. A verified result means the selected fields were read back successfully. You may also load connected devices or explicitly confirm a reboot. Wi-Fi changes and reboot can interrupt connectivity.

**Wi-Fi radio transmit power (experimental):** When the gateway returns a recognized `transmissionPower` percentage field, the dashboard shows the current value independently for 2.4 GHz and 5 GHz and lets you enter an integer from 10% to 100%, with quick presets at 10%, 25%, 50% and 100%. The 50% and 100% choices follow the community [HINT Control 1.16.0 release](https://github.com/zacharee/ArcadyanKVD21Control/releases); 10%, 25%, and all other nonstandard percentages are experimental, not verified settings for every G4AR firmware. The firmware may reject or ignore them. Other existing percentage values are displayed and preserved unless changed. If the field is missing or has a different format, the control is disabled. This is Wi-Fi transmit power, not cellular tower signal strength, and the percentage does not measure actual RF output. Values outside 10–100%, including values above 100%, cannot be written. Use Ethernet when testing; the app verifies configuration readback, not physical transmit power.

In separate dashboard mode only: for Docker Compose, set `MINT_GATEWAY_PASSWORD` in the protected local `.env` and recreate the service. For systemd, set it in the root-owned environment file and restart the service. For multiple TMI connections in a native deployment, use `MINT_GATEWAY_PASSWORD_<ID>` (uppercase slug, hyphens replaced with underscores, e.g. `MINT_GATEWAY_PASSWORD_MINT`), not the generic variable. For multi-gateway Docker deployments, pass each corresponding variable into the container explicitly. The monitoring token remains read-only: management requires an authenticated administrator session or explicit Basic authentication. Gateway management is only enabled for configured TMI connections with a literal private/local IPv4 origin.

**Compatibility and precautions:** The implementation targets the community-documented G4AR firmware 1.00.18 shape: `auth/login`, `network/configuration/v2?get=ap` and `?set=ap`, `network/telemetry?get=clients`, and `gateway/reset?set=reboot`. It requires the v2 `ssids` array and rejects unknown settings, missing/masked Wi-Fi keys, and stale revisions. The complete current AP configuration stays on the server; only allowlisted fields are modified and transmitted back to the gateway. Passwords and bearer tokens are never returned to the browser or stored in SQLite. The app makes one write request and checks readback; if the outcome is uncertain, reload over Ethernet before retrying. It does not automatically roll back or replay changes. Firmware can reject certain changes even when the fields are present.

SSID creation/deletion, channel selection, firewall/port forwarding, account settings, and factory reset are **not** supported. The gateway API is unofficial. A typical gateway uses plain HTTP on the LAN; its login and Wi-Fi key travel unencrypted between the monitor and gateway, so keep that network trusted and never expose the gateway API publicly.

### Internet speed tests (no separate server required)

Open **Settings → Internet speed test**, select your connection, choose **Ookla Speedtest**, read the linked license, terms and privacy notice, and accept them if your use is permitted. Optionally enable **Run automatically when online** (six hours is the suggested interval), then click **Set up Ookla and save**. Use **Performance history → Run server test** for an on-demand measurement. Settings are stored in the local SQLite database, survive restarts, and take effect without restarting the monitor.

- The installer detects an existing official Ookla CLI or downloads version 1.2.0 directly from Ookla into `tools/ookla` beside the database. No sudo, system package manager, third-party Python dependency, separate test server, or Docker is required. Automatic setup targets Linux x86-64/ARM64, macOS Intel/Apple Silicon and Windows x64; other platforms require a compatible official CLI on PATH. These targets are implemented but not all tested on real hardware. The monitor's other probes/deployment steps are primarily Linux-oriented. For a failed installation, check permissions and connectivity, install the official CLI from [Ookla's download page](https://www.speedtest.net/apps/cli) if necessary, then retry setup.
- The installer verifies pinned SHA-256 archive digests from the [Linux packaging recipe](https://github.com/atomlong/ookla-speedtest-bin/blob/master/PKGBUILD), [official Ookla Homebrew formula](https://github.com/teamookla/homebrew-speedtest/blob/master/speedtest.rb) and [Microsoft WinGet manifest](https://github.com/microsoft/winget-pkgs/blob/master/manifests/o/Ookla/Speedtest/CLI/1.2.0/Ookla.Speedtest.CLI.installer.yaml), reads only the expected executable, and checks its version output before use. Mint Internet does not redistribute Ookla's binary. Updating the pinned version requires a project update with newly verified checksums.
- **Consent and privacy:** Ookla's CLI is subject to its [EULA](https://www.speedtest.net/about/eula), [terms](https://www.speedtest.net/about/terms) and [privacy policy](https://www.speedtest.net/about/privacy). It is intended for permitted personal, non-commercial use on a personal computer. The monitor only invokes the test and passes the license/privacy acceptance flags after explicit administrator opt-in. Ookla receives test traffic and may collect connection metadata; the monitor stores measurement values, not Ookla's raw responses, IP addresses or share URLs.
- Automatic Ookla testing is optional, only runs while the monitor's internet probes report online, and supports intervals of 1–24 hours. Manual tests have a five-minute cooldown; timing is measured from the last completed attempt. Full-speed tests can consume substantial data and temporarily saturate the connection. Only one server test runs across the monitor at a time. Disable the schedule or select **Disabled** to stop new tests; this does not uninstall the binary or clear historical measurements.
- Results include download/upload in Mbps, latency/jitter in milliseconds, and packet loss when returned. Existing iperf3 history is retained and new results carry a provider field. When available, Prometheus exports `mint_speedtest_latency_ms`, `mint_speedtest_jitter_ms` and `mint_speedtest_packet_loss_percent` for Ookla. If source-IP binding is configured, the CLI receives that address via its IP binding option; verify your actual policy-routing path on multi-WAN deployments.

### Advanced: scheduled iperf3 speed tests

Install iperf3 on a server you own or have permission to use and start a server:

```bash
iperf3 -s -p 5201
```

Restrict TCP 5201 to the intended clients using your firewall or VPN. Never leave an unrestricted bandwidth-test service open to the internet. Set the connection's `speed_host` and optional `speed_port` in config.json. Existing configured iperf3 targets retain their automatic schedule by default; select iperf3 (advanced) in Settings to override scheduling without editing the configuration. The service starts a bounded forward test and reverse test when online and due, with only one connection running a speed test at a time. These are **endpoint-to-endpoint TCP throughput measurements**, not a maximum-speed ISP certification. The target bitrate controls bandwidth usage (at defaults, roughly 125 MB total payload for both directions if the rate is reached, plus overhead). Raise the bitrate/duration only with consideration for your available bandwidth and data limits. Failed tests are stored as missing values. The latest and historical results are visible in the dashboard and API.

### Alerts

All alerts are disabled until configured. Set any combination of:

- `MINT_WEBHOOK_URL`: receives JSON with `connection`, `event`, and `message`.
- `MINT_DISCORD_WEBHOOK`: incoming Discord webhook URL.
- `MINT_TELEGRAM_TOKEN` and `MINT_TELEGRAM_CHAT`: Telegram bot token and chat ID.

Weak-signal alerts are separate and off by default. Set `MINT_SIGNAL_ALERTS=1` to be told when a 4G or 5G band's RSRP drops below `MINT_RSRP_THRESHOLD` (default -110 dBm) or its SINR below `MINT_SINR_THRESHOLD` (default 0 dB). You get one alert per drop, at most one per band every `MINT_SIGNAL_COOLDOWN` minutes (default 5). This needs a gateway that reports signal readings; alerts also appear in the event log.

Event kinds: `outage`, `recovered`, `ip_changed`, `weak_signal`. Notifications are sent once per detected transition, without the actual IP address in alert text. They are best-effort: failures are logged without secrets, and they are not queued or retried. The event log remains available locally. Alert delivery requires working internet routing from the monitor; an alert during a total outage may fail. A single failed sample can trigger a transition, so tune the interval and probe targets accordingly.

## Advanced control center

### Manual and browser throughput tests

Select a provider in Settings, then click **Performance history → Run server test**. The selected server-side test runs asynchronously, appears in the historical charts, and resets the next scheduled test based on completion time. Only one server test runs at once; a manual iperf3 test has a 30-second completion cooldown and an Ookla test has a five-minute cooldown.

**Run browser test** transfers exactly 8 MiB of random data in each direction between your browser and this monitor. It needs no installed client software on Windows/macOS/Linux or mobile platforms. This is a finite-transfer estimate including request overhead, not a maximum-line-rate benchmark; results are displayed locally in the browser and are not mixed into the historical server tests. If the monitor is on the LAN, it measures LAN/Wi-Fi, not the ISP. To measure a remote internet path from a client, use the dashboard hosted on a trusted external server over HTTPS; if you need an integrated remote browser-test target, that is future work.

### Diagnostics, cellular details and multi-WAN

Use Diagnostics to check the configured ping target, packet loss, RTT standard deviation (variation, not one-way jitter), public IPv4 and system DNS lookup of the public-IP provider. No arbitrary destinations can be entered from the browser. Serving-cell telemetry is an authenticated, allowlisted G4AR request; firmware may return an unsupported format. Multi-connection cards show each configured link's probe status but do not assert which WAN your router has selected; use policy routing and/or isolated monitoring instances to identify each path. Direct router controller integration, tower geolocation, traceroute, usage counters and scheduled/automatic gateway reboot are not implemented.

### Prometheus / Grafana

Scrape `/metrics` with the existing monitoring-only API token or HTTP Basic authentication. Example Prometheus job (use your HTTPS/private monitor address and a protected token file):

```yaml
scrape_configs:
  - job_name: mint-internet
    scheme: https
    metrics_path: /metrics
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/mint-token
    static_configs:
      - targets: ["mint.example.internal"]
```

Metrics include `mint_probe_online`, `mint_sample_age_seconds`, `mint_latency_ms`, `mint_packet_loss_percent`, `mint_rtt_variation_ms`, `mint_availability_24h_percent`, `mint_signal_rsrp`, `mint_signal_sinr`, `mint_download_mbps` and `mint_upload_mbps`, labeled by connection and cellular radio where relevant. Unavailable readings are omitted; check sample age. Grafana can visualize these metrics from Prometheus and Home Assistant/n8n can use the authenticated REST endpoints and existing webhooks. A packaged Grafana dashboard and a native Home Assistant plugin are not included.

### Optional Dynamic DNS (No-IP or Cloudflare)

Disabled by default. Configure only hostnames and records you manage, and ensure the intended WAN is selected. The monitor sends its observed public IPv4 on first successful probe and subsequent changes; state is persisted in SQLite. Updates occur at most once every five minutes per connection, with one-hour backoff following an error. Changing the configuration target resets that target's history. It does not confirm inbound reachability through CGNAT.

In a connection object with ID `mint`, set one of:

```json
"ddns": {"provider":"noip","hostname":"your-host.ddns.net"}
```

Add these private entries to your mode-0600 `.env` (use a scoped DDNS key, not your account password):

```dotenv
MINT_DDNS_USERNAME_MINT=your_ddns_key_username
MINT_DDNS_PASSWORD_MINT=your_ddns_key_password
```

Or configure an existing Cloudflare A record:

```json
"ddns": {"provider":"cloudflare","hostname":"your-host.example.com","zone_id":"YOUR_32_HEX_ZONE_ID","record_id":"YOUR_32_HEX_RECORD_ID"}
```

Set `MINT_DDNS_TOKEN_MINT` in `.env` to a zone-scoped DNS edit token. The app verifies the exact A record name, updates only its content, and checks the returned address. Never use an unrestricted global API key. For different IDs, uppercase the slug and replace hyphens with underscores. Docker Compose users must explicitly pass the corresponding DDNS variables into the service environment. Credentials are never sent to the local API or logs. See [No-IP update protocol](https://developer.noip.com/reference/nic_update) and [Cloudflare DNS record update](https://developers.cloudflare.com/api/dns/records/methods/edit/). All provider tests are mocked; no live DNS records were changed.

## API

The monitoring API returns JSON. Times are Unix seconds (UTC); numbers with unavailable measurements are null. API clients authenticate by sending an explicit HTTP Basic Authorization header, or configure `MINT_API_TOKEN` and pass `Authorization: Bearer <token>`. Browser clients use the dashboard session cookie. The server no longer sends a Basic authentication challenge; API clients should send credentials preemptively. Avoid putting credentials in command history or URLs. For example, from the monitor host:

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

History and speeds accept `hours` (1–8760; default 24) and `limit` (1–10000; default 1000). Events accepts `limit` up to 1000. The login page, its static assets and the login/logout routes are accessible without a session; other application endpoints require authentication. `GET /metrics` is also available for authenticated monitoring clients. The browser speed endpoints, local settings, diagnostics, manual speed test, speed settings and gateway credential routes require an administrator session or explicit API Basic authentication and same-origin actions for transfers/writes. The API never accepts a user-supplied network target or arbitrary gateway command.

Optional management routes (dashboard session or explicit API Basic auth; monitoring tokens are read-only):

| Method / endpoint | Result |
| --- | --- |
| GET `/api/v1/connections/{id}/wifi` | Redacted Wi-Fi settings and revision |
| POST `/api/v1/connections/{id}/wifi` | Apply explicitly confirmed allowlisted changes |
| GET `/api/v1/connections/{id}/clients` | Connected devices |
| POST `/api/v1/connections/{id}/reboot` | Confirmed reboot request |

POST requests require JSON and `X-Mint-Action: confirmed`. Wi-Fi update body format: `{"revision":"<revision from GET>","confirm":true,"ssids":[{"index":0,"name":"New SSID"}]}`. Optional per-SSID changes: `password`, `broadcast`, `bands` (array of `2.4ghz` and/or `5.0ghz`). Optional `radios` maps a band to a boolean; optional `powers` maps a band to an integer from 10 to 100 (for example, `"powers":{"2.4ghz":50,"5.0ghz":100}`). GET reports recognized current percentage strings in `powers` and quick presets in `power_options`, community-reported reference values in `power_reference_options`, and experimental input limits in `power_range`. Reboot body: `{"confirm":true,"action":"reboot"}`. A stale revision or unverified write returns HTTP 409. Monitoring Bearer tokens cannot call these routes.

Speed settings: POST `/api/v1/connections/{id}/speed-settings` with administrator session or explicit API Basic auth, `X-Mint-Action: confirmed` and JSON such as `{"provider":"ookla","automatic":true,"interval":21600,"accept_ookla":true,"confirm":true}`. Only use `accept_ookla:true` after reviewing and accepting the provider terms and privacy notice. Provider may be `off`, `iperf3` or `ookla`. Iperf3 requires the configured target; its allowed interval is 300–86400 seconds, while Ookla allows 3600–86400. The setup request may download the fixed vendor archive if the official executable is not present. `POST /api/v1/connections/{id}/speed-test` with `{"confirm":true}` starts an asynchronous manual check using the selected provider. GET status includes `speed_provider`, `speed_automatic`, `speed_interval`, `speed_next` (Unix time or null), readiness and setup availability. `speeds` results may include provider, latency, jitter, packet loss and a sanitized failure message.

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
cp -n config.example.json config.json
python3 -m mintmonitor
```

Open http://127.0.0.1:8080 (or use the SSH tunnel described above). The native default database is `data/monitor.sqlite3`.

For a persistent systemd installation, install the code under `/opt/mint-internet`, create a dedicated non-login system user, make `/var/lib/mint-internet` writable by that user, copy `config.example.json` to `/etc/mint-internet/config.json`, and use the example unit in [deploy/mint-internet.service](deploy/mint-internet.service). Create an empty environment file for gateway mode, or set `MINT_PASSWORD` for separate dashboard mode and any optional notification settings in a root-owned mode-0600 file at `/etc/mint-internet/environment`. Use `sudo systemctl daemon-reload && sudo systemctl enable --now mint-internet` after installing the unit in `/etc/systemd/system/`. The service binds to localhost; use HTTPS or an SSH tunnel for remote access.

## Development and tests

```bash
python3 -m unittest discover -s tests -v
node --check mintmonitor/static/app.js && node --check mintmonitor/static/manage.js && node --check mintmonitor/static/control.js
```

The tests cover configuration validation, gateway parsing/fallback, sensitive-field filtering, probe behavior, database/history/retention, transitions, and HTTP authentication, management authorization and CSRF protection, sanitized gateway responses, safe readback, and simulated Wi-Fi writes and reboot. The GitHub Actions workflow also builds and smoke-tests Docker. The unit tests use simulated telemetry and do not require your hardware or internet connection.

## References

- [Mint Home MINTernet setup](https://www.mintmobile.com/5g-home-internet/support/)
- [HINT Control](https://github.com/zacharee/ArcadyanKVD21Control)
- [Community documentation for T-Mobile G4AR local API](https://github.com/joaovorocha/tmobile-g4ar-local-api)
- [iperf3 documentation](https://software.es.net/iperf/)
