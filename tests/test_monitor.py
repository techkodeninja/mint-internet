import base64
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from mintmonitor.config import Connection, Settings
from mintmonitor.monitor import changes
from mintmonitor.probes import normalize_tmi, sample, speed_test, TmiGateway, public_ip
from mintmonitor.storage import Storage
from mintmonitor.server import handler_factory

PAYLOAD = {"device":{"model":"Test gateway","softwareVersion":"1.2.3","imei":"private"},
           "time":{"upTime":12345}, "signal":{"5g":{"bands":["n41"],"rsrp":-92,"sinr":18,"cid":123},
           "4g":{"bands":["b2"],"rsrq":-12,"rssi":-65,"rsrp":"-104"}}}

class ConfigTests(unittest.TestCase):
    def test_default(self):
        c = Connection.parse({"id":"mint"})
        self.assertEqual(c.gateway, "http://192.168.12.1")
        self.assertIsNone(c.speed_host)

    def test_validation(self):
        for entry in ({"id":"../bad"}, {"id":"ok","gateway":"file:///etc/passwd"},
                      {"id":"ok","gateway":"http://admin:secret@router"},
                      {"id":"ok","gateway":"http://router/path"},
                      {"id":"ok","speed_seconds":100}, {"id":"ok","ping_target":"--help"},
                      {"id":"ok","interface":"eth0"}):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                Connection.parse(entry)

    def test_secrets_required(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ, {}, clear=True):
            p=Path(d)/"config.json"
            p.write_text(json.dumps({"auth_mode":"dashboard","connections":[{"id":"mint"}]}))
            os.environ.update(MINT_CONFIG=str(p),MINT_DB=str(Path(d)/"db"))
            with patch("mintmonitor.config.sys.stdin.isatty",return_value=False),self.assertRaises(ValueError):
                Settings.load()

class GatewayTests(unittest.TestCase):
    def test_allowlist(self):
        result = normalize_tmi(PAYLOAD)
        self.assertEqual(result["signal"]["5g"]["rsrp"], -92)
        self.assertEqual(result["signal"]["4g"]["rsrp"], -104)
        self.assertEqual(result["uptime_seconds"], 12345)
        self.assertNotIn("imei", json.dumps(result))
        self.assertNotIn("cid", result["signal"]["5g"])

    def test_partial_bad_payload(self):
        self.assertIsNone(normalize_tmi({"error":"unsupported"}))
        self.assertIsNone(normalize_tmi([]))
        result = normalize_tmi({"signal":{"5g":{"rsrp":"NaN","sinr":True,"bands":"n41"}}})
        self.assertIsNone(result["signal"]["5g"]["rsrp"])
        self.assertIsNone(result["signal"]["5g"]["sinr"])
        self.assertEqual(result["signal"]["5g"]["bands"], [])

    @patch("mintmonitor.probes.curl", side_effect=["not json", json.dumps(PAYLOAD)])
    def test_tmi_fallback(self, curl):
        result = TmiGateway().read(Connection.parse({"id":"mint"}))
        self.assertEqual(result["status"], "available")
        self.assertEqual(curl.call_count, 2)

    @patch("mintmonitor.probes.curl", return_value=None)
    def test_unavailable(self, curl):
        self.assertEqual(TmiGateway().read(Connection.parse({"id":"mint"})), {"status":"unavailable"})

    @patch("mintmonitor.probes.ping_details", return_value={"latency_ms":None,"packet_loss_percent":None,"rtt_variation_ms":None})
    @patch("mintmonitor.probes.public_ip", return_value="8.8.8.8")
    def test_public_ip_success_without_ping(self, ip, ping):
        row = sample(Connection.parse({"id":"test","adapter":"none"}))
        self.assertTrue(row["online"])
        self.assertEqual(row["gateway"]["status"], "disabled")

    @patch("mintmonitor.probes.curl", return_value="192.168.1.4")
    def test_private_ip_not_public(self, curl):
        self.assertIsNone(public_ip(Connection.parse({"id":"test"})))

    @patch("mintmonitor.probes.run", side_effect=[json.dumps({"end":{"sum_received":{"bits_per_second":12000000}}}), None])
    def test_speed_partial_failure(self, run):
        result = speed_test(Connection.parse({"id":"mint","speed_host":"iperf.example.com","interface":"192.168.1.9"}))
        self.assertEqual(result, {"upload_mbps":12.0, "download_mbps":None})
        self.assertIn("-B",run.call_args_list[0].args[0]); self.assertIn("-R",run.call_args_list[1].args[0])

class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(str(Path(self.tmp.name)/"test.sqlite"))
    def tearDown(self):
        self.tmp.cleanup()
    def test_history_uptime_and_retention(self):
        now = time.time()
        self.storage.record("samples","a",{"online":True,"public_ip":"8.8.8.8"},now-100)
        self.storage.record("samples","a",{"online":False,"public_ip":None},now-50)
        self.storage.record("samples","b",{"online":True},now)
        self.storage.record("samples","a",{"online":False},now-86400*2)
        self.assertEqual(self.storage.uptime("a",now-1000), {"samples":2,"percent":50.0})
        self.assertEqual(self.storage.last_ip("a"),"8.8.8.8")
        self.assertFalse(self.storage.latest("samples","a")["online"])
        self.storage.prune(1)
        self.assertEqual(len(self.storage.series("samples","a")),2)
        self.storage.event("a","outage","Probe failures")
        self.assertEqual(self.storage.events("a")[0]["kind"],"outage")
        self.assertEqual(self.storage.events("b"),[])

    def test_events(self):
        old = {"online":False,"public_ip":None}
        new = {"online":True,"public_ip":"8.8.8.8"}
        self.assertEqual([k for k,_ in changes(old,new,"1.1.1.1")],["recovered","ip_changed"])
        self.assertEqual(changes(None,new),[])
        self.assertEqual(changes(new,new),[])

class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        settings = Settings((Connection.parse({"id":"test","adapter":"none"}),),str(Path(self.tmp.name)/"db"),60,30,
                            "127.0.0.1",8080,"admin","test-long-password","token-with-24-characters",None,None,"","")
        self.storage = Storage(settings.db)
        self.storage.record("samples","test",{"online":True,"latency_ms":12.0,"gateway":{"status":"disabled"}})
        self.server = ThreadingHTTPServer(("127.0.0.1",0),handler_factory(settings,self.storage))
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.basic = "Basic "+base64.b64encode(b"admin:test-long-password").decode()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def req(self,path,auth=None,method="GET"):
        headers = {"Authorization":auth} if auth else {}
        with urlopen(Request(self.base+path,headers=headers,method=method),timeout=3) as r:
            return r.status,r.read()

    def test_unauthenticated(self):
        self.assertEqual(self.req("/healthz")[0],200)
        self.assertIn(b"Sign in",self.req("/")[1])
        self.assertIn(b"Sign in",self.req("/login")[1])
        self.assertEqual(self.req("/style.css")[0],200)
        for path in ("/api/v1/connections","/app.js"):
            with self.assertRaises(HTTPError) as exc:
                self.req(path)
            self.assertEqual(exc.exception.code,401)

    def test_api_history_status_and_dashboard(self):
        code, data = self.req("/api/v1/connections", self.basic)
        self.assertEqual(code,200)
        self.assertEqual(json.loads(data)["connections"][0]["latest"]["latency_ms"],12)
        code,data = self.req("/api/v1/connections/test/history?hours=1", "Bearer token-with-24-characters")
        self.assertEqual(len(json.loads(data)["items"]),1)
        self.assertIn(b"Sign in",self.req("/",self.basic)[1])
        self.assertIn(b"refresh()",self.req("/app.js",self.basic)[1])

    def test_validation_and_readonly(self):
        for path, code in (("/api/v1/connections/test/history?hours=0",400),
                           ("/api/v1/connections/missing/status",404),("/.env",404)):
            with self.assertRaises(HTTPError) as exc:
                self.req(path,self.basic)
            self.assertEqual(exc.exception.code,code)
        with self.assertRaises(HTTPError) as exc:
            self.req("/api/v1/connections/test/reboot",self.basic,"POST")
        self.assertEqual(exc.exception.code,405)

if __name__ == "__main__":
    unittest.main()
