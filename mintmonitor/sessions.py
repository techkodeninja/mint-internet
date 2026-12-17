"""Bounded, in-memory dashboard sessions and web-login attempt throttling."""
import hashlib
import re
import secrets
import threading
import time
from collections import deque
from http.cookies import CookieError, SimpleCookie

COOKIE_NAME = "mint_session"
SESSION_SECONDS = 12 * 60 * 60
IDLE_SECONDS = 60 * 60
MAX_SESSIONS = 128
ATTEMPT_WINDOW = 60
ATTEMPTS_PER_PEER = 8
ATTEMPTS_TOTAL = 60

def cookie_token(value):
    try:
        cookie = SimpleCookie(value)
        token = cookie[COOKIE_NAME].value if COOKIE_NAME in cookie else None
        return token if token and re.fullmatch(r"[A-Za-z0-9_-]{43}",token) else None
    except (CookieError, ValueError):
        return None

def session_cookie(token=None, secure=False):
    cookie = f"{COOKIE_NAME}={token or ''}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS if token else 0}"
    return cookie + ("; Secure" if secure else "")

class Sessions:
    def __init__(self):
        self._entries = {}
        self._lock = threading.RLock()

    def _prune(self, now):
        for key in list(self._entries):
            if min(self._entries[key]) <= now:
                del self._entries[key]

    @staticmethod
    def _key(token):
        return hashlib.sha256(token.encode("ascii")).digest()

    def create(self):
        with self._lock:
            now = time.monotonic()
            self._prune(now)
            if len(self._entries) >= MAX_SESSIONS:
                del self._entries[min(self._entries,key=lambda key:self._entries[key][0])]
            token = secrets.token_urlsafe(32)
            self._entries[self._key(token)] = (now + SESSION_SECONDS,now + IDLE_SECONDS)
            return token

    def valid(self, token):
        if not token:
            return False
        with self._lock:
            now = time.monotonic()
            self._prune(now)
            key = self._key(token)
            if key not in self._entries:
                return False
            expiry, _ = self._entries[key]
            self._entries[key] = (expiry, now + IDLE_SECONDS)
            return True

    def revoke(self, token):
        if token:
            with self._lock:
                self._entries.pop(self._key(token),None)

    def clear(self):
        with self._lock:
            self._entries.clear()

class LoginThrottle:
    """Bound concurrent/failed password attempts across web login and Basic API auth."""
    def __init__(self):
        self._attempts = deque()
        self._lock = threading.Lock()

    def begin(self, peer):
        with self._lock:
            now = time.monotonic()
            while self._attempts and self._attempts[0][0] <= now - ATTEMPT_WINDOW:
                self._attempts.popleft()
            if len(self._attempts) >= ATTEMPTS_TOTAL or sum(p == peer for _,p,_ in self._attempts) >= ATTEMPTS_PER_PEER:
                return None
            ticket = object()
            self._attempts.append((now,peer,ticket))
            return ticket

    def finish(self, ticket, success):
        if success:
            with self._lock:
                self._attempts = deque(entry for entry in self._attempts if entry[2] is not ticket)
