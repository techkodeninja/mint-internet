import base64
import copy
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from mintmonitor.config import Connection, Settings
from mintmonitor.g4ar import AP_GET, AP_SET, CLIENTS, LOGIN, REBOOT, G4AR, ManagementError, plan_changes
from mintmonitor.server import handler_factory
from mintmonitor.storage import Storage

AP = {"2.4ghz":{"isRadioEnabled":True,"channel":"Auto","transmissionPower":"100%","unrelated":7},
      "5.0ghz":{"isRadioEnabled":True,"channel":"Auto","transmissionPower":"50%"},
      "bandSteering":{"isEnabled":True},
      "ssids":[{"ssidName":"Original","wpaKey":"old-password","2.4ghzSsid":True,
                "5.0ghzSsid":True,"isBroadcastEnabled":True,"encryptionVersion":"WPA2/WPA3","guest":False}]}

class FakeGateway(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self, status, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(status); self.send_header("Content-Length",str(len(data))); self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer test-token":
            return self.reply(401)
        if self.path == AP_GET:
            return self.reply(200,self.server.ap)
        if self.path == CLIENTS:
            return self.reply(200,{"clients":{"clients":{"ethernet":[{"name":"Beelink","ipv4":"192.168.12.2","mac":"secret","connected":True}]}}})
        self.reply(404)
    def do_POST(self):
        length = int(self.headers.get("Content-Length","0"))
        body = json.loads(self.rfile.read(length)) if length else None
        if self.path == LOGIN:
            if body != {"username":"admin","password":"gateway-password"}:
                return self.reply(401)
            return self.reply(200,{"auth":{"token":"test-token"}})
        if self.headers.get("Authorization") != "Bearer test-token":
            return self.reply(401)
        if self.path == AP_SET:
            self.server.writes += 1
            if not self.server.ignore:
                self.server.ap = body
            return self.reply(200)
        if self.path == REBOOT:
            self.server.reboots += 1; return self.reply(200)
        self.reply(404)

class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.gateway = ThreadingHTTPServer(("127.0.0.1",0),FakeGateway)
        self.gateway.ap = copy.deepcopy(AP); self.gateway.writes = 0; self.gateway.reboots = 0; self.gateway.ignore = False
        self.thread = threading.Thread(target=self.gateway.serve_forever,daemon=True); self.thread.start()
        self.connection = Connection.parse({"id":"mint","gateway":f"http://127.0.0.1:{self.gateway.server_port}"})
        self.client = G4AR(self.connection,"gateway-password")
    def tearDown(self):
        self.gateway.shutdown(); self.gateway.server_close(); self.thread.join()
    def test_read_and_verified_update(self):
        wifi = self.client.wifi()
        self.assertNotIn("old-password",json.dumps(wifi))
        self.assertNotIn("test-token",json.dumps(wifi))
        self.assertEqual(wifi["ssids"][0]["name"],"Original")
        with patch("mintmonitor.g4ar.time.sleep"):
            result = self.client.update({"revision":wifi["revision"],"confirm":True,
                        "ssids":[{"index":0,"name":"New network","password":"new-secure-password","bands":["5.0ghz"],"broadcast":False}],
                        "radios":{"2.4ghz":False}})
        self.assertEqual(result["status"],"verified")
        self.assertEqual(self.gateway.ap["ssids"][0]["ssidName"],"New network")
        self.assertEqual(self.gateway.ap["ssids"][0]["wpaKey"],"new-secure-password")
        self.assertEqual(self.gateway.ap["ssids"][0]["encryptionVersion"],"WPA2/WPA3")
        self.assertEqual(self.gateway.ap["2.4ghz"]["unrelated"],7)
        self.assertFalse(self.gateway.ap["2.4ghz"]["isRadioEnabled"])
        self.assertNotIn("new-secure-password",json.dumps(result))
        self.assertEqual(self.gateway.writes,1)
    def test_radio_power_verified_independently(self):
        wifi = self.client.wifi()
        self.assertEqual(wifi["powers"], {"2.4ghz":"100%","5.0ghz":"50%"})
        self.assertEqual(wifi["power_options"], [10,25,50,100])
        self.assertEqual(wifi["power_reference_options"], [50,100])
        self.assertEqual(wifi["power_range"], {"min":10,"max":100})
        with patch("mintmonitor.g4ar.time.sleep"):
            result = self.client.update({"revision":wifi["revision"],"confirm":True,
                                         "powers":{"2.4ghz":50,"5.0ghz":100}})
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["wifi"]["powers"], {"2.4ghz":"50%","5.0ghz":"100%"})
        self.assertEqual(self.gateway.ap["2.4ghz"]["unrelated"], 7)
        self.assertEqual(self.gateway.ap["ssids"], AP["ssids"])
        self.assertEqual(self.gateway.writes, 1)

    def test_low_power_presets_readback(self):
        wifi = self.client.wifi()
        with patch("mintmonitor.g4ar.time.sleep"):
            result = self.client.update({"revision":wifi["revision"],"confirm":True,
                                         "powers":{"2.4ghz":10,"5.0ghz":25}})
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["wifi"]["powers"], {"2.4ghz":"10%","5.0ghz":"25%"})
        self.assertEqual(self.gateway.ap["ssids"], AP["ssids"])
        self.assertEqual(self.gateway.writes, 1)

    def test_radio_power_unverified_never_replays(self):
        wifi = self.client.wifi()
        self.gateway.ignore = True
        with patch("mintmonitor.g4ar.time.sleep"), self.assertRaises(ManagementError) as e:
            self.client.update({"revision":wifi["revision"],"confirm":True,"powers":{"2.4ghz":50}})
        self.assertEqual(e.exception.status,409)
        self.assertEqual(self.gateway.writes,1)

    def test_radio_power_missing_or_unknown_format(self):
        del self.gateway.ap["2.4ghz"]["transmissionPower"]
        self.gateway.ap["5.0ghz"]["transmissionPower"] = 100
        wifi = self.client.wifi()
        self.assertEqual(wifi["powers"], {})
        for band in ("2.4ghz","5.0ghz"):
            with self.assertRaises(ManagementError) as e:
                self.client.update({"revision":wifi["revision"],"confirm":True,"powers":{band:50}})
            self.assertEqual(e.exception.status,400)
        self.assertEqual(self.gateway.writes,0)

    def test_stale_revision_and_validation(self):
        wifi = self.client.wifi()
        for invalid in ("bad", "é"*64):
            with self.assertRaises(ManagementError) as e:
                self.client.update({"revision":invalid,"confirm":True,"ssids":[{"index":0,"name":"New"}]})
            self.assertEqual(e.exception.status,409)
        with self.assertRaises(ManagementError):
            self.client.update({"revision":wifi["revision"],"confirm":True,"ssids":[{"index":0,"password":"bad"}]})
        self.assertEqual(self.gateway.writes,0)
    def test_masked_secret_fails_closed(self):
        self.gateway.ap["ssids"][0]["wpaKey"] = "********"
        wifi = self.client.wifi()
        with self.assertRaises(ManagementError):
            self.client.update({"revision":wifi["revision"],"confirm":True,"ssids":[{"index":0,"name":"New"}]})
        self.assertEqual(self.gateway.writes,0)
    def test_unsupported_schema(self):
        self.gateway.ap = {"2.4ghz":{"ssid":{}}}
        with self.assertRaises(ManagementError):
            self.client.wifi()
        self.assertEqual(self.gateway.writes,0)
    def test_unverified_never_replays(self):
        wifi = self.client.wifi()
        self.gateway.ignore = True
        with patch("mintmonitor.g4ar.time.sleep"),self.assertRaises(ManagementError) as e:
            self.client.update({"revision":wifi["revision"],"confirm":True,"ssids":[{"index":0,"name":"New"}]})
        self.assertEqual(e.exception.status,409)
        self.assertEqual(self.gateway.writes,1)
    def test_clients_reboot_and_login_failure(self):
        self.assertEqual(self.client.clients()["clients"][0]["name"],"Beelink")
        self.assertNotIn("secret",json.dumps(self.client.clients()))
        with self.assertRaises(ManagementError): self.client.reboot({"confirm":False,"action":"reboot"})
        self.assertEqual(self.gateway.reboots,0)
        self.assertEqual(self.client.reboot({"confirm":True,"action":"reboot"})["status"],"accepted")
        self.assertEqual(self.gateway.reboots,1)
        with self.assertRaises(ManagementError):
            G4AR(self.connection,"wrong").wifi()

class ValidationTests(unittest.TestCase):
    def test_other_current_power_preserved(self):
        ap = copy.deepcopy(AP)
        ap["2.4ghz"]["transmissionPower"] = "25%"
        updated, checks = plan_changes(ap, {"confirm":True,"powers":{"5.0ghz":100}})
        self.assertEqual(updated["2.4ghz"]["transmissionPower"],"25%")
        self.assertEqual(checks,[("radio","5.0ghz","transmissionPower","100%")])
        self.assertEqual(ap["5.0ghz"]["transmissionPower"],"50%")

    def test_custom_radio_power(self):
        for value in (10,25,73,99,100):
            with self.subTest(value=value):
                updated, _ = plan_changes(AP,{"confirm":True,"powers":{"2.4ghz":value}})
                self.assertEqual(updated["2.4ghz"]["transmissionPower"],f"{value}%")
                self.assertEqual(updated["5.0ghz"],AP["5.0ghz"])

    def test_invalid_radio_power(self):
        for powers in ({"2.4ghz":9},{"2.4ghz":101},{"2.4ghz":150},
                       {"2.4ghz":True},{"2.4ghz":"50"},{"2.4ghz":50.0},
                       {"6ghz":50},[],None):
            with self.subTest(powers=powers), self.assertRaises(ManagementError):
                plan_changes(AP,{"confirm":True,"powers":powers})

    def test_invalid_fields(self):
        invalid = [{"ssid":[{}]}, {"ssids":[{"index":0,"name":"A"*33}]},
                   {"ssids":[{"index":0,"bands":[]}]},{"ssids":[{"index":0,"channel":36}]},
                   {"ssids":[{"index":0,"name":"\u0000bad"}]},{"radios":{"5.0ghz":1}},
                   {"ssids":[{"index":True,"name":"test"}]}]
        for payload in invalid:
            with self.subTest(payload=payload),self.assertRaises(ManagementError):
                plan_changes(AP,{"confirm":True,**payload})
        self.assertEqual(AP["ssids"][0]["ssidName"],"Original")

class ApiManagementTests(unittest.TestCase):
    setUp = GatewayTests.setUp
    tearDown = GatewayTests.tearDown
    # Reuse simulated gateway for an end-to-end authenticated API regression.
    def test_api_auth_csrf_and_confirm(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d)/"db")
            settings = Settings((self.connection,),path,60,30,"127.0.0.1",8080,"admin","dashboard-password",
                                "token-read-only-test-1234",None,None,"","")
            with patch.dict(os.environ,{"MINT_GATEWAY_PASSWORD":"gateway-password"}):
                http = ThreadingHTTPServer(("127.0.0.1",0),handler_factory(settings,Storage(path)))
            thread = threading.Thread(target=http.serve_forever,daemon=True); thread.start()
            try:
                base = f"http://127.0.0.1:{http.server_port}/api/v1/connections/mint/"
                basic = "Basic " + base64.b64encode(b"admin:dashboard-password").decode()
                def req(resource,authorization,body=None,header=True,site=None):
                    headers = {"Authorization":authorization,"Content-Type":"application/json"}
                    if header: headers["X-Mint-Action"]="confirmed"
                    if site: headers["Sec-Fetch-Site"]=site
                    data = json.dumps(body).encode() if body is not None else None
                    with urlopen(Request(base+resource,headers=headers,data=data),timeout=3) as r:
                        return json.loads(r.read())
                with self.assertRaises(HTTPError) as error:
                    req("wifi","Bearer token-read-only-test-1234")
                self.assertEqual(error.exception.code,403)
                wifi = req("wifi",basic)
                update = {"revision":wifi["revision"],"confirm":True,"ssids":[{"index":0,"name":"Updated"}],"powers":{"2.4ghz":50}}
                for arguments in ((basic,False,None),(basic,True,"cross-site"),("Bearer token-read-only-test-1234",True,None)):
                    auth,header,site=arguments
                    with self.assertRaises(HTTPError) as error:
                        req("wifi",auth,update,header,site)
                    self.assertEqual(error.exception.code,403)
                self.assertEqual(self.gateway.writes,0)
                with patch("mintmonitor.g4ar.time.sleep"):
                    result=req("wifi",basic,update)
                self.assertEqual(result["status"],"verified")
                self.assertEqual(self.gateway.writes,1)
                self.assertNotIn("old-password",json.dumps(result))
                self.assertEqual(result["wifi"]["powers"]["2.4ghz"],"50%")
            finally:
                http.shutdown(); http.server_close(); thread.join()
