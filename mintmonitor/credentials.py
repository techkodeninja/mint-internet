"""Local credential store, automatic .env loading, and one-time setup support."""
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import stat
import tempfile
import threading
from pathlib import Path

def load_dotenv(path=".env"):
    """Read literal assignments, never execute shell code or expand substitutions."""
    file = Path(path)
    if not file.is_file():
        return
    if stat.S_IMODE(file.stat().st_mode) & 0o077:
        raise ValueError(".env must be private; run chmod 600 .env")
    for n, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or not re.fullmatch(r"MINT_[A-Z0-9_]+", key.strip()):
            raise ValueError(f"Invalid .env assignment on line {n}")
        try:
            parts = shlex.split(value, comments=True, posix=True)
        except ValueError:
            raise ValueError(f"Invalid .env quoting on line {n}") from None
        if len(parts) > 1:
            raise ValueError(f"Quote values containing spaces on .env line {n}")
        os.environ.setdefault(key.strip(), parts[0] if parts else "")

def password_hash(password):
    if not isinstance(password,str) or not 12 <= len(password) <= 256:
        raise ValueError("Dashboard password must contain 12–256 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256",password.encode(),salt,240000)
    return salt.hex()+":"+digest.hex()

def verify_password(password, encoded):
    try:
        salt, digest = encoded.split(":")
        calculated = hashlib.pbkdf2_hmac("sha256",password.encode(),bytes.fromhex(salt),240000)
        return hmac.compare_digest(calculated,bytes.fromhex(digest))
    except (ValueError, TypeError, UnicodeError):
        return False

class Credentials:
    def __init__(self,path):
        self.path = Path(path)
        self.lock = threading.RLock()

    def read(self):
        with self.lock:
            if not self.path.exists():
                return {}
            if self.path.is_symlink() or not self.path.is_file() or stat.S_IMODE(self.path.stat().st_mode) & 0o077:
                raise ValueError("Credential file must be a private, regular file (mode 0600)")
            value = json.loads(self.path.read_text())
            if not isinstance(value,dict) or not isinstance(value.get("gateways",{}),dict):
                raise ValueError("Invalid credential file")
            return value

    def update(self, callback):
        with self.lock:
            value = self.read()
            callback(value)
            self.path.parent.mkdir(parents=True,exist_ok=True)
            fd,tmp = tempfile.mkstemp(prefix=".credentials-",dir=self.path.parent)
            try:
                with os.fdopen(fd,"w") as file:
                    json.dump(value,file); file.flush(); os.fsync(file.fileno())
                os.replace(tmp,self.path)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
            return value
