import base64
import json
import copy
import os
import tempfile
import threading
import unittest
from dataclasses import replace
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from mintmonitor.config import Connection, Settings
from mintmonitor.credentials import Credentials, password_hash
from mintmonitor.g4ar import ManagementError
from test_g4ar import FakeGateway, AP
from mintmonitor.server import handler_factory
from mintmonitor.sessions import Sessions, LoginThrottle, SESSION_SECONDS, IDLE_SECONDS, cookie_token, session_cookie
from mintmonitor.storage import Storage

class SessionTests(unittest.TestCase):
    def test_session_expiry_revoke_and_clear(self):
        sessions=Sessions()
        with patch("mintmonitor.sessions.time.monotonic",return_value=100):
            first=sessions.create(); second=sessions.create()
            self.assertTrue(sessions.valid(first));self.assertNotEqual(first,second)
            sessions.revoke(second);self.assertFalse(sessions.valid(second))
        with patch("mintmonitor.sessions.time.monotonic",return_value=100+SESSION_SECONDS):
            self.assertFalse(sessions.valid(first))
            third=sessions.create();sessions.clear();self.assertFalse(sessions.valid(third))
        self.assertIsNone(cookie_token("mint_session=invalid"))
        self.assertEqual(cookie_token(session_cookie(first)),first)
        self.assertIn("Secure",session_cookie(first,secure=True))
        self.assertIn("Max-Age=0",session_cookie())

    def test_idle_timeout_and_activity(self):
        sessions=Sessions()
        with patch("mintmonitor.sessions.time.monotonic",return_value=100):
            token=sessions.create()
        with patch("mintmonitor.sessions.time.monotonic",return_value=100+IDLE_SECONDS-1):
            self.assertTrue(sessions.valid(token))
        with patch("mintmonitor.sessions.time.monotonic",return_value=100+IDLE_SECONDS*2):
            self.assertFalse(sessions.valid(token))

    def test_login_throttle(self):
        throttle=LoginThrottle()
        with patch("mintmonitor.sessions.time.monotonic",return_value=100):
            for _ in range(8):self.assertTrue(throttle.begin("peer"))
            self.assertFalse(throttle.begin("peer"))
            ticket=throttle.begin("other");self.assertTrue(ticket)
            throttle.finish(ticket,True)
        with patch("mintmonitor.sessions.time.monotonic",return_value=161):
            self.assertTrue(throttle.begin("peer"))

class WebLoginTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=str(Path(self.tmp.name)/"db")
        self.c=Connection.parse({"id":"mint"})
        self.settings=Settings((self.c,),self.db,60,30,"127.0.0.1",8080,"admin","initial-dashboard-password","monitoring-token-123456789",None,None,"","",str(Path(self.tmp.name)/"credentials.json"))
        self.storage=Storage(self.db)
        self.server=ThreadingHTTPServer(("127.0.0.1",0),handler_factory(self.settings,self.storage))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.basic="Basic "+base64.b64encode(b"admin:initial-dashboard-password").decode()
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.tmp.cleanup()
    def req(self,path,body=None,headers=None):
        method="GET" if body is None else "POST"
        headers=dict(headers or {})
        if body is not None:
            headers.setdefault("Content-Type","application/json")
            body=json.dumps(body).encode()
        conn=HTTPConnection("127.0.0.1",self.server.server_port,timeout=5)
        try:
            conn.request(method,path,body=body,headers=headers)
            r=conn.getresponse()
            return r.status,r.read(),dict(r.getheaders())
        finally:conn.close()
    def login(self,password="initial-dashboard-password",headers=None):
        return self.req("/api/v1/auth/login",{"username":"admin","password":password},{"X-Mint-Action":"confirmed",**(headers or {})})
    def cookie(self, result):
        self.assertEqual(result[0],200)
        self.assertIn("HttpOnly",result[2]["Set-Cookie"])
        self.assertIn("SameSite=Strict",result[2]["Set-Cookie"])
        return result[2]["Set-Cookie"].split(";",1)[0]
    def test_web_login_logout_cookie_and_api_compatibility(self):
        status,_,headers=self.req("/")
        self.assertEqual(status,303);self.assertEqual(headers["Location"],"/login")
        self.assertNotIn("WWW-Authenticate",headers)
        self.assertIn(b"Sign in",self.req("/login")[1])
        self.assertEqual(self.req("/login.js")[0],200)
        status,_,headers=self.req("/api/v1/connections")
        self.assertEqual(status,401);self.assertNotIn("WWW-Authenticate",headers)
        self.assertEqual(self.req("/api/v1/connections",headers={"Authorization":self.basic})[0],200)
        self.assertEqual(self.req("/api/v1/connections",headers={"Authorization":"Bearer monitoring-token-123456789"})[0],200)
        self.assertEqual(self.req("/api/v1/settings",headers={"Authorization":"Bearer monitoring-token-123456789"})[0],403)
        self.assertEqual(self.req("/api/v1/connections",headers={"Authorization":self.basic,"X-Mint-Session":"required"})[0],401)
        status,_,headers=self.login("incorrect")
        self.assertEqual(status,401);self.assertNotIn("Set-Cookie",headers)
        cookie=self.cookie(self.login())
        browser={"Cookie":cookie,"X-Mint-Session":"required","Sec-Fetch-Site":"same-origin"}
        self.assertIn(b"Internet health",self.req("/",headers=browser)[1])
        self.assertEqual(self.req("/api/v1/settings",headers=browser)[0],200)
        self.assertEqual(self.req("/login",headers=browser)[2]["Location"],"/")
        # A logout without the explicit same-origin action cannot revoke the session.
        self.assertEqual(self.req("/api/v1/auth/logout",{},browser)[0],403)
        self.assertEqual(self.req("/api/v1/settings",headers=browser)[0],200)
        result=self.req("/api/v1/auth/logout",{},dict(browser,**{"X-Mint-Action":"confirmed"}))
        self.assertEqual(result[0],200);self.assertIn("Max-Age=0",result[2]["Set-Cookie"])
        self.assertEqual(self.req("/api/v1/settings",headers=browser)[0],401)
        self.assertEqual(self.req("/",headers=browser)[2]["Location"],"/login")
        # Even cached Basic credentials cannot rescue an expired browser session.
        self.assertEqual(self.req("/api/v1/settings",headers={**browser,"Authorization":self.basic})[0],401)

    def test_login_csrf_and_password_change_revocation(self):
        self.assertEqual(self.req("/api/v1/auth/login",{"username":"admin","password":"initial-dashboard-password"})[0],403)
        self.assertEqual(self.login(headers={"Sec-Fetch-Site":"cross-site"})[0],403)
        first=self.cookie(self.login());second=self.cookie(self.login())
        self.assertNotEqual(first,second)
        result=self.req("/api/v1/settings",{"password":"new-dashboard-password","confirm":True},
                        {"Cookie":first,"X-Mint-Action":"confirmed","X-Mint-Session":"required"})
        self.assertEqual(result[0],200);self.assertIn("Max-Age=0",result[2]["Set-Cookie"])
        for cookie in (first,second):
            self.assertEqual(self.req("/api/v1/settings",headers={"Cookie":cookie,"X-Mint-Session":"required"})[0],401)
        self.assertEqual(self.login()[0],401)
        new=self.cookie(self.login("new-dashboard-password"))
        self.assertEqual(self.req("/api/v1/settings",headers={"Cookie":new,"X-Mint-Session":"required"})[0],200)
    def test_rate_limit_http_response(self):
        for _ in range(8):self.assertEqual(self.login("incorrect")[0],401)
        response=self.login("incorrect")
        self.assertEqual(response[0],429);self.assertEqual(response[2]["Retry-After"],"60")
        self.assertEqual(self.req("/api/v1/connections",headers={"Authorization":self.basic})[0],429)


class GatewayLoginTests(WebLoginTests):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=str(Path(self.tmp.name)/"db")
        self.gateway=ThreadingHTTPServer(("127.0.0.1",0),FakeGateway)
        self.gateway.ap=copy.deepcopy(AP)
        self.gt=threading.Thread(target=self.gateway.serve_forever,daemon=True);self.gt.start()
        self.c=Connection.parse({"id":"mint","gateway":f"http://127.0.0.1:{self.gateway.server_port}"})
        self.path=str(Path(self.tmp.name)/"credentials.json")
        self.settings=Settings((self.c,),self.db,60,30,"127.0.0.1",8080,"admin","","monitoring-token-123456789",None,None,"","",self.path,auth_gateway="mint")
        self.storage=Storage(self.db)
        self.server=ThreadingHTTPServer(("127.0.0.1",0),handler_factory(self.settings,self.storage))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
        self.gateway.shutdown();self.gateway.server_close();self.gt.join();self.tmp.cleanup()

    # Gateway-mode behavior differs from the separate-password tests.
    def test_web_login_logout_cookie_and_api_compatibility(self):
        self.assertIn(b"gateway admin password",self.req("/login")[1])
        self.assertEqual(self.login("initial-dashboard-password")[0],401)
        self.assertEqual(self.login("")[0],401)
        monitor={"Authorization":"Bearer monitoring-token-123456789"}
        self.assertFalse(json.loads(self.req("/api/v1/connections/mint/status",headers=monitor)[1])["management_enabled"])
        self.assertEqual(self.req("/api/v1/connections/mint/wifi",headers=monitor)[0],403)
        cookie=self.cookie(self.login("gateway-password"))
        headers={"Cookie":cookie,"X-Mint-Action":"confirmed","X-Mint-Session":"required"}
        self.assertEqual(json.loads(self.req("/api/v1/settings",headers=headers)[1])["auth_mode"],"gateway")
        status=json.loads(self.req("/api/v1/connections/mint/status",headers=headers)[1])
        self.assertTrue(status["gateway_login"])
        self.assertTrue(status["management_enabled"])
        self.assertEqual(self.req("/api/v1/connections/mint/wifi",headers=headers)[0],200)
        self.assertFalse(Path(self.path).exists(),"Gateway login must not write the password to disk")
        basic="Basic "+base64.b64encode(b"admin:gateway-password").decode()
        self.assertEqual(self.req("/api/v1/connections",headers={"Authorization":basic})[0],200)
        self.assertEqual(self.req("/api/v1/auth/logout",{},headers)[0],200)
        self.assertEqual(self.req("/api/v1/settings",headers=headers)[0],401)

    def test_login_csrf_and_password_change_revocation(self):
        self.assertEqual(self.login("gateway-password",{"Sec-Fetch-Site":"cross-site"})[0],403)
        cookie=self.cookie(self.login("gateway-password"))
        headers={"Cookie":cookie,"X-Mint-Action":"confirmed","X-Mint-Session":"required"}
        self.assertEqual(self.req("/api/v1/settings",{"password":"new-dashboard-password","confirm":True},headers)[0],409)
        self.assertEqual(self.req("/api/v1/connections/mint/credentials",{"password":"","confirm":True},headers)[0],409)

    def test_rate_limit_http_response(self):
        for _ in range(8):self.assertEqual(self.login("incorrect")[0],401)
        self.assertEqual(self.login("gateway-password")[0],429)

    def test_gateway_unavailable_fails_closed(self):
        with patch("mintmonitor.g4ar.G4AR.login",side_effect=ManagementError("Network failed")):
            result=self.login("gateway-password")
            self.assertEqual(result[0],503)
            self.assertNotIn("Set-Cookie",result[2])
        self.assertEqual(self.login("gateway-password")[0],200)


class GatewayModeConfigTests(unittest.TestCase):
    def test_default_no_password_and_explicit_upgrade(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{"MINT_DB":str(Path(d)/"db")},clear=True):
            config=Path(d)/"config.json"
            raw={"connections":[{"id":"mint"}]}
            config.write_text(json.dumps(raw));os.environ["MINT_CONFIG"]=str(config)
            settings=Settings.load()
            self.assertEqual(settings.auth_gateway,"mint")
            self.assertFalse(settings.bootstrap)
            self.assertEqual(settings.password,"")
            Credentials(settings.credential_path).update(lambda data:data.update(dashboard_hash=password_hash("old-dashboard-password")))
            self.assertIsNone(Settings.load().auth_gateway)
            raw["auth_mode"]="gateway";config.write_text(json.dumps(raw))
            settings=Settings.load()
            self.assertEqual(settings.auth_gateway,"mint")
            self.assertIsNone(settings.password_hash)
            for gateway in ("http://8.8.8.8","http://example.com"):
                raw["connections"][0]["gateway"]=gateway;config.write_text(json.dumps(raw))
                with self.assertRaises(ValueError):Settings.load()
            raw["connections"]=[{"id":"mint"},{"id":"other"}];config.write_text(json.dumps(raw))
            with self.assertRaises(ValueError):Settings.load()
