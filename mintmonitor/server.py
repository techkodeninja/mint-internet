"""Authenticated monitoring, opt-in gateway management and local administration."""
import base64
import hmac
import html
import json
import logging
import os
import socketserver
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .credentials import Credentials, password_hash, verify_password
from .g4ar import ManagementError, managers_for, G4AR, local_gateway
from .integrations import diagnostics, prometheus
from .ookla import OoklaError
from .sessions import Sessions, LoginThrottle, cookie_token, session_cookie, ATTEMPT_WINDOW

STATIC = Path(__file__).with_name("static")
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/manage.js": ("manage.js", "text/javascript; charset=utf-8"),
          "/control.js": ("control.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}
PUBLIC_ASSETS = {"/login":("login.html","text/html; charset=utf-8"),
                 "/login.js":("login.js","text/javascript; charset=utf-8"),
                 "/style.css":ASSETS["/style.css"]}
TRANSFER_SIZE = 8 * 1024 * 1024

def verify_login(username, password, settings):
    if settings.auth_gateway or not isinstance(username,str) or not isinstance(password,str) or not password:
        return False
    try:
        user_ok = hmac.compare_digest(username.encode(),settings.username.encode())
        password_ok = (verify_password(password,settings.password_hash) if settings.password_hash else
                       hmac.compare_digest(password.encode(),settings.password.encode()))
        return user_ok and password_ok
    except UnicodeError:
        return False

def authorized(header, settings, verify=verify_login):
    if header.startswith("Bearer ") and settings.token:
        return hmac.compare_digest(header[7:].encode(), settings.token.encode())
    if header.startswith("Basic "):
        try:
            raw = base64.b64decode(header[6:], validate=True)
            username,password = raw.decode().split(":",1)
            return verify(username,password,settings)
        except (ValueError, UnicodeError):
            return False
    return False

class Server(ThreadingHTTPServer):
    # HTTPServer.server_bind does a reverse DNS lookup for its own name, which can
    # block for over 30 seconds on macOS. Nothing here uses that name.
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def handler_factory(settings, storage, monitor=None):
    active = settings
    store = Credentials(settings.credential_path) if settings.credential_path else None
    saved = store.read() if store else {}
    connections = {c.id:c for c in settings.connections}
    managers = managers_for(settings.connections,saved.get("gateways"))
    # The login gateway must be verified live, not via a stale cached credential.
    if settings.auth_gateway:
        managers.pop(settings.auth_gateway, None)
    admin_lock = threading.RLock()
    sessions = Sessions()
    login_throttle = LoginThrottle()
    transfer_lock = threading.Lock()
    diagnostic_lock = threading.Lock()
    transfer_payload = None

    def authenticate(username, password, current):
        if not current.auth_gateway:
            return verify_login(username, password, current)
        if username != "admin" or not isinstance(password, str) or not 1 <= len(password) <= 256:
            return False
        # Login uses only the administrator-configured private gateway. No browser
        # supplied target or saved password can bypass the gateway's authentication.
        c = connections[current.auth_gateway]
        with admin_lock:
            existing = managers.get(c.id)
            candidate = existing if existing and hmac.compare_digest(existing.password.encode(), password.encode()) else G4AR(c, password, existing.lock if existing else None)
            try:
                with candidate.lock:
                    candidate.login()
            except ManagementError as error:
                if error.upstream in (401, 403):
                    return False
                raise ManagementError("Unable to verify the gateway login. Check that the Mint gateway is reachable and supports the TMI login API.", 503) from None
            if existing and existing is not candidate:
                sessions.clear()
            managers[c.id] = candidate
            return True

    def status(c):
        last = storage.latest("samples",c.id)
        return {"id":c.id,"name":c.name,"adapter":c.adapter,"gateway_url":c.gateway,"ping_target":c.ping_target,
                "gateway_login":c.id==settings.auth_gateway,"management_enabled":c.id in managers,"management_available":c.adapter=="tmi" and local_gateway(c.gateway),
                "ddns_enabled":bool(c.ddns),"ddns_status":(storage.ddns(c.id,json.dumps(c.ddns,sort_keys=True)) if c.ddns else None),
                **(monitor.speed_info(c) if monitor else {"speed_enabled":bool(c.speed_host),"speed_running":False,
                    "speed_provider":"iperf3" if c.speed_host else "off","speed_automatic":bool(c.speed_host),
                    "speed_interval":c.speed_interval,"speed_iperf_available":bool(c.speed_host)}),
                "interval_seconds":settings.interval,"latest":last,
                "stale":last is None or time.time()-last["ts"]>max(180,settings.interval*3),
                "uptime_24h":storage.uptime(c.id,time.time()-86400),"speed":storage.latest("speeds",c.id)}

    class Handler(BaseHTTPRequestHandler):
        server_version = f"MintInternet/{__version__}"
        sys_version = ""

        def log_message(self,fmt,*args):
            logging.getLogger(__name__).debug("HTTP request handled")

        def send(self,code,data,media="application/json",extra=None):
            self.send_response(code)
            self.send_header("Content-Type",media)
            self.send_header("Content-Length",str(len(data)))
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("X-Frame-Options","DENY")
            self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
            for key,value in (extra or {}).items(): self.send_header(key,value)
            self.end_headers()
            try: self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError): pass

        def json(self,code,value,extra=None):
            self.send(code,json.dumps(value,allow_nan=False).encode(),extra=extra)

        def session_token(self):
            return cookie_token(self.headers.get("Cookie",""))

        def session_valid(self):
            return sessions.valid(self.session_token())

        def browser_request(self):
            # Do not reuse Basic credentials cached by browsers from older
            # versions of the dashboard after users log out.
            return self.headers.get("Sec-Fetch-Mode") is not None or self.headers.get("X-Mint-Session") == "required"

        def redirect(self, location):
            self.send(303,b"",extra={"Location":location})

        def api_role(self):
            # Only API clients may use the legacy Authorization header. Cache
            # one password verification for a request that also calls admin().
            if hasattr(self,"_api_role"): return self._api_role
            header = self.headers.get("Authorization","")
            self._api_role = None
            if self.browser_request():
                return None
            if header.startswith("Basic "):
                ticket = login_throttle.begin(self.client_address[0])
                if ticket is None:
                    self._api_role = "limited"
                else:
                    valid = False
                    try:
                        valid = authorized(header,active,authenticate)
                    except ManagementError:
                        self._api_role = "unavailable"
                    finally:
                        login_throttle.finish(ticket,valid)
                    if valid: self._api_role = "admin"
            elif header.startswith("Bearer ") and authorized(header,active):
                self._api_role = "monitor"
            return self._api_role

        def rate_limited(self):
            self.json(429,{"error":"Too many login attempts. Try again in one minute."},{"Retry-After":str(ATTEMPT_WINDOW)})

        def gateway_unavailable(self):
            self.json(503,{"error":"Unable to verify the gateway login. Check that the Mint gateway is reachable and supports the TMI login API."})

        def auth(self):
            if self.session_valid(): return True
            role = self.api_role()
            if role in ("admin","monitor"): return True
            if role == "limited": self.rate_limited(); return False
            if role == "unavailable": self.gateway_unavailable(); return False
            # Never emit a Basic challenge: browsers must show the login page.
            self.json(401,{"error":"Authentication required. Sign in again."})
            return False

        def admin(self):
            if self.session_valid(): return True
            role = self.api_role()
            if role == "admin": return True
            if role == "limited": self.rate_limited(); return False
            if role == "unavailable": self.gateway_unavailable(); return False
            code = 401 if self.browser_request() else 403
            self.json(code,{"error":"Dashboard administrator authentication required."})
            return False

        def login(self):
            if not self.action(): return
            raw = self.read_body(16384)
            if raw is None: return
            try:
                body = json.loads(raw)
                if (not isinstance(body,dict) or set(body)!={"username","password"}
                        or not isinstance(body["username"],str) or not isinstance(body["password"],str)):
                    raise ValueError
            except (ValueError,UnicodeError):
                self.json(400,{"error":"Invalid login request."}); return
            ticket = login_throttle.begin(self.client_address[0])
            if ticket is None:
                self.rate_limited(); return
            with admin_lock:
                valid = False
                try:
                    valid = authenticate(body["username"],body["password"],active)
                except ManagementError:
                    self.gateway_unavailable(); return
                except UnicodeError:
                    valid = False
                finally:
                    login_throttle.finish(ticket,valid)
                if not valid:
                    self.json(401,{"error":"Incorrect username or password."}); return
                sessions.revoke(self.session_token())
                token = sessions.create()
            self.json(200,{"status":"signed_in"},{"Set-Cookie":session_cookie(token,active.secure_cookie)})

        def logout(self):
            if not self.action(): return
            raw = self.read_body(1024)
            if raw is None: return
            try:
                if json.loads(raw) != {}: raise ValueError
            except (ValueError,UnicodeError):
                self.json(400,{"error":"Invalid logout request."}); return
            sessions.revoke(self.session_token())
            self.json(200,{"status":"signed_out"},{"Set-Cookie":session_cookie(secure=active.secure_cookie)})

        def action(self,media="application/json"):
            if (self.headers.get("X-Mint-Action")=="confirmed" and
                self.headers.get("Sec-Fetch-Site","same-origin") in ("same-origin","none") and
                self.headers.get_content_type()==media):
                return True
            self.json(403,{"error":"Same-origin action and X-Mint-Action header required."})
            return False

        def read_body(self,limit,exact=None):
            try:
                length = int(self.headers.get("Content-Length","0"))
                if not 1<=length<=limit or (exact is not None and length!=exact) or self.headers.get("Transfer-Encoding"):
                    raise ValueError
                self.connection.settimeout(15)
                data = self.rfile.read(length)
                if len(data)!=length: raise ValueError
                return data
            except (ValueError,OSError):
                self.json(400,{"error":"Invalid request body size or transfer."})
                return None

        def setup_info(self):
            return {"setup_required":active.bootstrap,"persistence_enabled":store is not None,
                    "username":active.username,"auth_mode":"gateway" if active.auth_gateway else "dashboard","browser_test_bytes":TRANSFER_SIZE}

        def do_GET(self):
            nonlocal transfer_payload
            self.__dict__.pop("_api_role",None)
            parsed = urlsplit(self.path)
            if parsed.path=="/healthz":
                self.json(200,{"status":"ok"}); return
            if parsed.path == "/":
                if not self.session_valid():
                    self.redirect("/login"); return
            if parsed.path == "/login" and self.session_valid():
                self.redirect("/"); return
            if parsed.path in PUBLIC_ASSETS:
                file,content_type=PUBLIC_ASSETS[parsed.path]
                if parsed.path == "/login":
                    page = (STATIC/file).read_text(encoding="utf-8")
                    if not active.auth_gateway:
                        page = page.replace("Use your Mint/T-Mobile gateway admin password.", "Use your separate dashboard credentials.")
                        page = page.replace("Gateway management is enabled automatically after sign-in.", "First launch? Use the dashboard password you configured or the temporary password shown in your terminal.")
                    page = page.replace('value="admin"', 'value="'+html.escape(active.username,quote=True)+'"')
                    self.send(200,page.encode(),content_type)
                else:
                    self.send(200,(STATIC/file).read_bytes(),content_type)
                return
            if not self.auth(): return
            if parsed.path in ASSETS:
                file,content_type=ASSETS[parsed.path]
                self.send(200,(STATIC/file).read_bytes(),content_type); return
            if parsed.path=="/metrics":
                self.send(200,prometheus(settings,storage).encode(),"text/plain; version=0.0.4; charset=utf-8"); return
            if parsed.path=="/api/v1/settings":
                if self.admin(): self.json(200,self.setup_info())
                return
            if parsed.path=="/api/v1/browser-speed/download":
                if not self.admin(): return
                if self.headers.get("X-Mint-Action")!="confirmed" or self.headers.get("Sec-Fetch-Site","same-origin") not in ("same-origin","none"):
                    self.json(403,{"error":"Same-origin test required."}); return
                if not transfer_lock.acquire(blocking=False):
                    self.json(409,{"error":"Another browser test transfer is running."}); return
                try:
                    if transfer_payload is None: transfer_payload=os.urandom(TRANSFER_SIZE)
                    self.connection.settimeout(20)
                    self.send(200,transfer_payload,"application/octet-stream")
                finally: transfer_lock.release()
                return
            if parsed.path=="/api/v1/connections":
                self.json(200,{"connections":[status(c) for c in settings.connections]}); return
            parts=parsed.path.strip("/").split("/")
            if len(parts)==5 and parts[:3]==["api","v1","connections"] and parts[3] in connections:
                cid,resource=parts[3:]
                if resource in ("wifi","clients","cell"):
                    self.management(cid,resource); return
                if resource=="status":
                    self.json(200,status(connections[cid])); return
                query=parse_qs(parsed.query)
                try:
                    hours=int(query.get("hours",["24"])[0]); limit=int(query.get("limit",["1000"])[0])
                    if not 1<=hours<=8760 or not 1<=limit<=10000: raise ValueError
                except (ValueError,TypeError):
                    self.json(400,{"error":"hours must be 1–8760; limit must be 1–10000"});return
                if resource in ("history","speeds"):
                    self.json(200,{"items":storage.series("samples" if resource=="history" else "speeds",cid,time.time()-hours*3600,limit)});return
                if resource=="events":
                    self.json(200,{"items":storage.events(cid,min(limit,1000))});return
            self.json(404,{"error":"Not found"})

        def management(self,cid,resource,body=None):
            if not self.admin(): return
            manager=managers.get(cid)
            if manager is None:
                self.json(403,{"error":"Gateway management is not configured for this connection."});return
            try:
                if resource=="wifi": result=manager.wifi() if body is None else manager.update(body)
                elif resource=="clients" and body is None: result=manager.clients()
                elif resource=="cell" and body is None: result=manager.cell()
                elif resource=="reboot" and body is not None: result=manager.reboot(body)
                else:
                    self.json(405,{"error":"Unsupported management operation."});return
                self.json(200,result)
            except ManagementError as error: self.json(error.status,{"error":str(error)})

        def do_POST(self):
            nonlocal active,managers
            self.__dict__.pop("_api_role",None)
            path=urlsplit(self.path).path
            if path == "/api/v1/auth/login":
                self.login(); return
            if path == "/api/v1/auth/logout":
                self.logout(); return
            parts=path.strip("/").split("/")
            connection_route=len(parts)==5 and parts[:3]==["api","v1","connections"] and parts[3] in connections
            resource=parts[4] if connection_route else None
            if (path not in ("/api/v1/settings","/api/v1/browser-speed/upload")
                and (not connection_route or resource not in ("wifi","reboot","credentials","speed-test","speed-settings","diagnostics") or
                     (resource in ("wifi","reboot") and parts[3] not in managers))):
                self.json(405,{"error":"Operation not enabled."},{"Allow":"GET"});return
            if not self.admin(): return
            if path=="/api/v1/browser-speed/upload":
                if not self.action("application/octet-stream"):return
                if not transfer_lock.acquire(blocking=False):
                    self.json(409,{"error":"Another browser test transfer is running."});return
                try:
                    data=self.read_body(TRANSFER_SIZE,TRANSFER_SIZE)
                    if data is not None:self.json(200,{"bytes":len(data)})
                finally:transfer_lock.release()
                return
            if not self.action():return
            raw=self.read_body(16384)
            if raw is None:return
            try:
                body=json.loads(raw)
                if not isinstance(body,dict):raise ValueError
            except (ValueError,UnicodeError):
                self.json(400,{"error":"Invalid JSON request."});return
            try:
                if path=="/api/v1/settings":
                    if active.auth_gateway:raise ManagementError("Change the admin password on your gateway, not in this dashboard.",409)
                    if not store:raise ManagementError("Persistent settings unavailable.",409)
                    if set(body)!={"password","confirm"} or body["confirm"] is not True:raise ManagementError("Confirmation required.",400)
                    try: hashed=password_hash(body["password"])
                    except ValueError as e:raise ManagementError(str(e),400) from None
                    with admin_lock:
                        store.update(lambda data:data.update({"dashboard_hash":hashed}))
                        active=replace(active,password="",password_hash=hashed,bootstrap=False)
                        sessions.clear()
                    self.json(200,{"status":"saved","message":"Password saved. Sign in using the new password."},
                              {"Set-Cookie":session_cookie(secure=active.secure_cookie)});return
                cid=parts[3]; c=connections[cid]
                if resource=="credentials":
                    if cid==active.auth_gateway:raise ManagementError("Gateway management uses your sign-in credentials. Sign out and back in to refresh them.",409)
                    if not store or c.adapter!="tmi" or not local_gateway(c.gateway):raise ManagementError("Local TMI gateway and persistent storage required.",409)
                    if set(body)!={"password","confirm"} or body["confirm"] is not True or not isinstance(body["password"],str) or len(body["password"])>256:
                        raise ManagementError("Invalid gateway password or confirmation.",400)
                    password=body["password"]
                    with admin_lock:
                        existing=managers.get(cid) or next((m for m in managers.values() if m.connection.gateway==c.gateway),None)
                        lock=existing.lock if existing else threading.RLock()
                        with lock:
                            candidate=G4AR(c,password,lock) if password else None
                            if candidate: candidate.wifi() # Verify login and expected AP shape before storing.
                            store.update(lambda data:data.setdefault("gateways",{}).update({cid:{"gateway":c.gateway,"password":password}}))
                            if candidate: managers[cid]=candidate
                            else: managers.pop(cid,None)
                    self.json(200,{"status":"saved","management_enabled":bool(password)});return
                if resource=="speed-settings":
                    if not monitor: raise ManagementError("Speed test setup is unavailable.",409)
                    try: info=monitor.configure_speed(c,body)
                    except ValueError as error: raise ManagementError(str(error),400) from None
                    except OoklaError as error: raise ManagementError(str(error),409) from None
                    self.json(200,{"status":"saved",**info});return
                if resource=="speed-test":
                    if body!={"confirm":True} or body["confirm"] is not True:raise ManagementError("Confirmation required.",400)
                    state=monitor.start_speed(c,manual=True) if monitor else "disabled"
                    if state!="started":raise ManagementError({"disabled":"Enable a speed test provider in Settings first.","setup":"Run Ookla setup in Settings first.","busy":"A throughput test is already running.","cooldown":"Wait for the cooldown (5 minutes for Ookla; 30 seconds for iperf3)."}.get(state,"Test unavailable."),409)
                    self.json(202,{"status":"started"});return
                if resource=="diagnostics":
                    if not diagnostic_lock.acquire(blocking=False):raise ManagementError("Diagnostics already running.",409)
                    try:self.json(200,diagnostics(c))
                    finally:diagnostic_lock.release()
                    return
                self.management(cid,resource,body)
            except ManagementError as error:self.json(error.status,{"error":str(error)})
            except (OSError,ValueError):self.json(500,{"error":"Could not save settings or complete the local operation."})

    return Handler

def serve(settings,storage,monitor=None):
    with Server((settings.bind,settings.port),handler_factory(settings,storage,monitor)) as http:
        logging.info("Mint Internet listening on %s:%s",settings.bind,settings.port)
        http.serve_forever()
