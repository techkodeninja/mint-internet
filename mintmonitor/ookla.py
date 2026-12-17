"""Opt-in, locally installed official Ookla CLI. No third-party code is bundled."""
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from pathlib import Path
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

from .probes import number

VERSION = "1.2.0"
BASE = "https://install.speedtest.net/app/cli/"
# Pinned archive checksums from the Arch package recipe, Ookla's Homebrew
# formula and Microsoft's WinGet manifest (see README). Never use a moving URL.
ARCHIVES = {
    ("Linux", "x86_64"): ("linux-x86_64.tgz", "5690596c54ff9bed63fa3732f818a05dbc2db19ad36ed68f21ca5f64d5cfeeb7"),
    ("Linux", "aarch64"): ("linux-aarch64.tgz", "3953d231da3783e2bf8904b6dd72767c5c6e533e163d3742fd0437affa431bd3"),
    ("Darwin", "x86_64"): ("macosx-universal.tgz", "c9f8192149ebc88f8699998cecab1ce144144045907ece6f53cf50877f4de66f"),
    ("Darwin", "arm64"): ("macosx-universal.tgz", "c9f8192149ebc88f8699998cecab1ce144144045907ece6f53cf50877f4de66f"),
    ("Windows", "amd64"): ("win64.zip", "13e3d888b845d301a556419e31f14ab9bff57e3f06089ef2fd3bdc9ba6841efa"),
    ("Windows", "x86_64"): ("win64.zip", "13e3d888b845d301a556419e31f14ab9bff57e3f06089ef2fd3bdc9ba6841efa"),
}
MAX_ARCHIVE = 8 * 1024 * 1024
MAX_BINARY = 32 * 1024 * 1024

class OoklaError(Exception):
    pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def artifact():
    return ARCHIVES.get((platform.system(), platform.machine().lower()))

def fetch_archive(filename):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    url = BASE + f"ookla-speedtest-{VERSION}-{filename}"
    with opener.open(url, timeout=15) as reply:
        data = reply.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE:
        raise OoklaError("Speedtest download exceeded the size limit.")
    return data

def binary_from_archive(data, filename, checksum):
    if hashlib.sha256(data).hexdigest() != checksum:
        raise OoklaError("Speedtest download checksum did not match; nothing was installed.")
    # Read the single expected regular file. Do not extract arbitrary paths,
    # symlinks, executable scripts, or other archive entries.
    if filename.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            member = archive.getinfo("speedtest.exe")
            if not 0 < member.file_size <= MAX_BINARY:
                raise OoklaError("Unexpected Speedtest executable size.")
            return archive.read(member)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        members = [m for m in archive if m.name in ("speedtest", "./speedtest")]
        if len(members) != 1 or not members[0].isfile() or not 0 < members[0].size <= MAX_BINARY:
            raise OoklaError("Unexpected Speedtest archive contents.")
        with archive.extractfile(members[0]) as binary:
            return binary.read(MAX_BINARY + 1)

def process_env():
    # Do not pass dashboard/gateway passwords, notification tokens or other
    # Mint-specific configuration to the third-party executable.
    return {key:value for key,value in os.environ.items() if not key.startswith("MINT_")}

def official_binary(path):
    try:
        output = subprocess.run([str(path), "--version"], capture_output=True, text=True,
                                errors="replace", timeout=5, stdin=subprocess.DEVNULL, env=process_env())
        return output.returncode == 0 and "Speedtest by Ookla" in output.stdout
    except (OSError, subprocess.TimeoutExpired):
        return False

class Ookla:
    def __init__(self, data_dir):
        self.directory = Path(data_dir).resolve() / "tools" / "ookla"
        self.path = self.directory / ("speedtest.exe" if platform.system() == "Windows" else "speedtest")
        self.lock = threading.RLock()
        self._binary = None

    def available(self):
        return artifact() is not None or bool(shutil.which("speedtest")) or self.path.is_file()

    def ready(self):
        return bool(self._binary and Path(self._binary).is_file())

    def detect(self):
        with self.lock:
            if self.ready():
                return self._binary
            candidates = [self.path, shutil.which("speedtest")]
            for path in candidates:
                if path and Path(path).is_file() and official_binary(path):
                    self._binary = str(Path(path).resolve())
                    return self._binary
            return None

    def install(self):
        """Called only after administrator consent. Never install system-wide."""
        with self.lock:
            if self.detect():
                return
            entry = artifact()
            if not entry:
                raise OoklaError("No bundled setup for this platform. Install the official CLI and retry.")
            filename, checksum = entry
            tmp = None
            try:
                data = binary_from_archive(fetch_archive(filename), filename, checksum)
                self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                if self.directory.is_symlink() or self.path.is_symlink():
                    raise OoklaError("Unsafe Speedtest installation path.")
                fd, tmp = tempfile.mkstemp(prefix=".speedtest-", suffix=self.path.suffix, dir=self.directory)
                with os.fdopen(fd,"wb") as output:
                    output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
                os.chmod(tmp,0o700)
                if not official_binary(tmp):
                    raise OoklaError("The downloaded CLI could not run on this platform.")
                os.replace(tmp,self.path)
                self._binary = str(self.path)
            except (OSError, ValueError, KeyError, tarfile.TarError, zipfile.BadZipFile) as exc:
                raise OoklaError("Could not download or install the official Speedtest CLI. Check internet access and file permissions.") from None
            finally:
                if tmp and os.path.exists(tmp):
                    os.unlink(tmp)

    def test(self, connection):
        # Terms are checked by the monitor before this method can be called.
        path = self.detect()
        if not path:
            return failure("Official Speedtest CLI is missing; run setup again.")
        args = [path, "--format=json", "--progress=no", "--accept-license", "--accept-gdpr"]
        if connection.interface:
            args.append("--ip=" + connection.interface)
        try:
            # Keep Ookla's CLI settings inside the app data directory, including
            # on service accounts and containers that have no home directory.
            config = self.directory / "config"
            config.mkdir(mode=0o700,parents=True,exist_ok=True)
            env = {**process_env(),"HOME":str(config),"XDG_CONFIG_HOME":str(config),
                   "APPDATA":str(config),"LOCALAPPDATA":str(config)}
            result = subprocess.run(args, capture_output=True, text=True, errors="replace",
                                    stdin=subprocess.DEVNULL, timeout=120, env=env)
            if result.returncode or len(result.stdout) > 65536:
                return failure("Speedtest failed. Check connectivity and provider availability.")
            return normalize(json.loads(result.stdout))
        except (OSError, subprocess.TimeoutExpired, ValueError, TypeError):
            return failure("Speedtest timed out or returned an invalid result.")

def failure(message):
    return {"provider":"ookla","download_mbps":None,"upload_mbps":None,"error":message}

def normalize(result):
    """Keep metrics only: never store Ookla's IP, ISP, result URL or raw payload."""
    if not isinstance(result,dict) or result.get("type") != "result":
        return failure("Speedtest did not return a completed result.")
    def metric(section, key, scale=1):
        item = result.get(section)
        value = number(item.get(key)) if isinstance(item,dict) else None
        return round(value * scale,2) if value is not None and value >= 0 else None
    down = metric("download","bandwidth",8/1_000_000)
    up = metric("upload","bandwidth",8/1_000_000)
    if down is None or up is None:
        return failure("Speedtest returned incomplete throughput measurements.")
    loss = number(result.get("packetLoss"))
    return {"provider":"ookla","download_mbps":down,"upload_mbps":up,
            "latency_ms":metric("ping","latency"),"jitter_ms":metric("ping","jitter"),
            "packet_loss_percent":loss if loss is not None and 0 <= loss <= 100 else None}
