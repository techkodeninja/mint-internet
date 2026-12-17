import base64
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from unittest.mock import patch

from mintmonitor.config import Connection,Settings
from mintmonitor.credentials import Credentials,load_dotenv,password_hash,verify_password
from mintmonitor.ddns import parse_ddns,update,synchronize
from mintmonitor.monitor import Monitor
from mintmonitor.probes import ping_details
from mintmonitor.server import handler_factory,TRANSFER_SIZE
from mintmonitor.storage import Storage
from test_g4ar import FakeGateway,AP
import copy

class SetupTests(unittest.TestCase):
    def test_dotenv_literal_no_execution(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{},clear=True):
            p=Path(d)/".env";p.write_text("MINT_PASSWORD='literal $(command) # value'\nMINT_PORT=8080\n");p.chmod(0o600)
            load_dotenv(p)
            self.assertEqual(os.environ["MINT_PASSWORD"],"literal $(command) # value")
            self.assertEqual(os.environ["MINT_PORT"],"8080")
            p.chmod(0o644)
            with self.assertRaises(ValueError):load_dotenv(p)
    def test_private_hash(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"credentials.json";store=Credentials(p)
            hashed=password_hash("secure-long-password")
            store.update(lambda data:data.update(dashboard_hash=hashed))
            self.assertTrue(verify_password("secure-long-password",store.read()["dashboard_hash"]))
            self.assertFalse(verify_password("wrong",store.read()["dashboard_hash"]))
            self.assertNotIn("secure-long-password",p.read_text())
            self.assertEqual(stat.S_IMODE(p.stat().st_mode),0o600)
    def test_bootstrap_and_restart(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{"MINT_DB":str(Path(d)/"db")},clear=True):
            config=Path(d)/"config.json"
            config.write_text(json.dumps({"auth_mode":"dashboard","connections":[{"id":"mint"}]}))
            os.environ["MINT_CONFIG"]=str(config)
            with patch("mintmonitor.config.sys.stdin.isatty",return_value=True):
                settings=Settings.load()
            self.assertTrue(settings.bootstrap)
            Credentials(settings.credential_path).update(lambda x:x.update(dashboard_hash=password_hash("persistent-password")))
            next_settings=Settings.load()
            self.assertFalse(next_settings.bootstrap)
            self.assertTrue(verify_password("persistent-password",next_settings.password_hash))
    def test_ping_loss_and_variation(self):
        c=Connection.parse({"id":"mint"})
        with patch("mintmonitor.probes.subprocess.run") as command:
            command.return_value.returncode=0
            command.return_value.stdout="3 packets transmitted, 2 received, 33.333% packet loss\nrtt min/avg/max/mdev = 10.000/12.500/15.000/2.500 ms"
            self.assertEqual(ping_details(c),{"latency_ms":12.5,"packet_loss_percent":33.333,"rtt_variation_ms":2.5})

class DDNS(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_ddns({"provider":"noip","hostname":"Test.example.com"})["hostname"],"test.example.com")
        with self.assertRaises(ValueError):parse_ddns({"provider":"cloudflare","hostname":"bad/path"})
    def test_noip(self):
        c=Connection.parse({"id":"mint","ddns":{"provider":"noip","hostname":"test.example.com"}})
        with patch.dict(os.environ,{"MINT_DDNS_USERNAME_MINT":"key","MINT_DDNS_PASSWORD_MINT":"secret"}),patch("mintmonitor.ddns.request",return_value="good 8.8.8.8") as http:
            update(c,"8.8.8.8")
            self.assertIn("hostname=test.example.com",http.call_args.args[0])
            self.assertNotIn("secret",http.call_args.args[0])
    def test_cloudflare(self):
        c=Connection.parse({"id":"mint","ddns":{"provider":"cloudflare","hostname":"test.example.com","zone_id":"a"*32,"record_id":"b"*32}})
        previous={"success":True,"result":{"name":"test.example.com","type":"A","content":"1.1.1.1","proxied":True}}
        after={"success":True,"result":{"content":"8.8.8.8"}}
        with patch.dict(os.environ,{"MINT_DDNS_TOKEN_MINT":"secret"}),patch("mintmonitor.ddns.request",side_effect=[json.dumps(previous),json.dumps(after)]) as http:
            update(c,"8.8.8.8")
            self.assertEqual(http.call_args.args[2:],("PATCH",{"content":"8.8.8.8"}))
    def test_rate_limit_and_state(self):
        with tempfile.TemporaryDirectory() as d:
            store=Storage(str(Path(d)/"db"))
            c=Connection.parse({"id":"mint","ddns":{"provider":"noip","hostname":"test.example.com"}})
            with patch("mintmonitor.ddns.update") as provider:
                synchronize(store,c,"8.8.8.8");synchronize(store,c,"8.8.8.8");synchronize(store,c,"1.1.1.1")
                self.assertEqual(provider.call_count,1)
                self.assertEqual(store.events("mint")[0]["kind"],"ddns_updated")

class ControlApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.gateway=ThreadingHTTPServer(("127.0.0.1",0),FakeGateway)
        self.gateway.ap=copy.deepcopy(AP);self.gateway.writes=0;self.gateway.reboots=0;self.gateway.ignore=False
        self.gt=threading.Thread(target=self.gateway.serve_forever,daemon=True);self.gt.start()
        self.connection=Connection.parse({"id":"mint","gateway":f"http://127.0.0.1:{self.gateway.server_port}","speed_host":"iperf.example.com"})
        db=str(Path(self.tmp.name)/"db")
        self.credential_path=str(Path(self.tmp.name)/"credentials.json")
        self.settings=Settings((self.connection,),db,60,30,"127.0.0.1",8080,"admin","temporary-password","monitoring-token-12345678",None,None,"","",self.credential_path,None,True)
        self.store=Storage(db)
        self.store.record("samples","mint",{"online":True,"latency_ms":20,"packet_loss_percent":0,"gateway":{"signal":{"5g":{"rsrp":-92}}}})
        self.monitor=Monitor(self.settings,self.store)
        self.http=ThreadingHTTPServer(("127.0.0.1",0),handler_factory(self.settings,self.store,self.monitor))
        self.thread=threading.Thread(target=self.http.serve_forever,daemon=True);self.thread.start()
        self.base=f"http://127.0.0.1:{self.http.server_port}"
        self.auth="Basic "+base64.b64encode(b"admin:temporary-password").decode()
    def tearDown(self):
        self.http.shutdown();self.http.server_close();self.thread.join()
        self.gateway.shutdown();self.gateway.server_close();self.gt.join();self.tmp.cleanup()
    def req(self,path,body=None,auth=None,action=True,content="application/json"):
        headers={"Authorization":auth or self.auth,"Content-Type":content}
        if action:headers["X-Mint-Action"]="confirmed"
        if isinstance(body,dict):body=json.dumps(body).encode()
        with urlopen(Request(self.base+path,data=body,headers=headers),timeout=8) as r:
            return r.status,r.read()
    def test_setup_password_change_persistence(self):
        self.assertTrue(json.loads(self.req("/api/v1/settings")[1])["setup_required"])
        with self.assertRaises(HTTPError):
            self.req("/api/v1/settings",{"password":"new-long-password","confirm":True},action=False)
        self.assertEqual(self.req("/api/v1/settings",{"password":"new-long-password","confirm":True})[0],200)
        with self.assertRaises(HTTPError) as error:self.req("/api/v1/settings")
        self.assertEqual(error.exception.code,401)
        self.auth="Basic "+base64.b64encode(b"admin:new-long-password").decode()
        self.assertFalse(json.loads(self.req("/api/v1/settings")[1])["setup_required"])
        self.assertTrue(verify_password("new-long-password",Credentials(self.credential_path).read()["dashboard_hash"]))
    def test_gateway_connect_save_disable(self):
        base="/api/v1/connections/mint"
        with self.assertRaises(HTTPError):
            self.req(base+"/credentials",{"password":"wrong","confirm":True})
        self.assertFalse(Path(self.credential_path).exists())
        status,data=self.req(base+"/credentials",{"password":"gateway-password","confirm":True})
        self.assertEqual(status,200);self.assertNotIn(b"gateway-password",data)
        self.assertTrue(json.loads(self.req(base+"/status")[1])["management_enabled"])
        self.assertEqual(Credentials(self.credential_path).read()["gateways"]["mint"]["password"],"gateway-password")
        self.assertNotIn(b"old-password",self.req(base+"/wifi")[1])
        self.req(base+"/credentials",{"password":"","confirm":True})
        self.assertFalse(json.loads(self.req(base+"/status")[1])["management_enabled"])
    def test_manual_speed_and_prometheus(self):
        with patch("mintmonitor.monitor.speed_test",return_value={"download_mbps":25,"upload_mbps":10}):
            status,_=self.req("/api/v1/connections/mint/speed-test",{"confirm":True})
            self.assertEqual(status,202)
            for _ in range(50):
                if not self.monitor.speed_status(self.connection):break
                time.sleep(.02)
        self.assertEqual(self.store.latest("speeds","mint")["download_mbps"],25)
        with self.assertRaises(HTTPError):self.req("/api/v1/connections/mint/speed-test",{"confirm":True})
        metrics=self.req("/metrics",auth="Bearer monitoring-token-12345678")[1]
        self.assertIn(b'mint_signal_rsrp{connection="mint",radio="5g"} -92',metrics)
        self.assertIn(b'mint_download_mbps{connection="mint"} 25',metrics)
    def test_speed_setup_admin_and_persistence(self):
        base="/api/v1/connections/mint"
        body={"provider":"ookla","automatic":True,"interval":21600,"accept_ookla":True,"confirm":True}
        with patch.object(self.monitor.ookla,"install") as install,patch.object(self.monitor.ookla,"ready",return_value=True):
            for auth,action in (("Bearer monitoring-token-12345678",True),(None,False)):
                with self.assertRaises(HTTPError) as error:
                    self.req(base+"/speed-settings",body,auth=auth,action=action)
                self.assertEqual(error.exception.code,403)
            with self.assertRaises(HTTPError) as error:
                self.req(base+"/speed-settings",{**body,"accept_ookla":False})
            self.assertEqual(error.exception.code,400)
            install.assert_not_called()
            status,data=self.req(base+"/speed-settings",body)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(data)["speed_provider"],"ookla")
            self.assertEqual(self.store.speed_settings("mint")["interval"],21600)
            self.assertTrue(json.loads(self.req(base+"/status")[1])["speed_enabled"])
            install.assert_called_once()
    def test_browser_transfer(self):
        status,data=self.req("/api/v1/browser-speed/download")
        self.assertEqual(status,200);self.assertEqual(len(data),TRANSFER_SIZE)
        status,data=self.req("/api/v1/browser-speed/upload",b"x"*TRANSFER_SIZE,content="application/octet-stream")
        self.assertEqual(json.loads(data)["bytes"],TRANSFER_SIZE)
        with self.assertRaises(HTTPError):self.req("/api/v1/browser-speed/download",action=False)
        with self.assertRaises(HTTPError):self.req("/api/v1/browser-speed/upload",b"x",content="application/octet-stream")
    def test_fixed_diagnostics_and_bearer_restriction(self):
        with patch("mintmonitor.server.diagnostics",return_value={"target":"1.1.1.1"}) as mock:
            self.assertEqual(self.req("/api/v1/connections/mint/diagnostics",{"target":"untrusted.example"})[0],200)
            mock.assert_called_once_with(self.connection)
        with self.assertRaises(HTTPError) as error:
            self.req("/api/v1/settings",{"password":"new-long-password","confirm":True},auth="Bearer monitoring-token-12345678")
        self.assertEqual(error.exception.code,403)

if __name__=="__main__":unittest.main()
