import hashlib
import io
import json
import os
import tarfile
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mintmonitor.config import Connection, Settings
from mintmonitor.monitor import Monitor
from mintmonitor.ookla import Ookla, OoklaError, binary_from_archive, normalize
from mintmonitor.storage import Storage

RESULT = {
    "type":"result","download":{"bandwidth":12500000},"upload":{"bandwidth":3125000},
    "ping":{"latency":23.15,"jitter":3.5},"packetLoss":0.0,
    "interface":{"externalIp":"192.0.2.1"},"result":{"url":"https://example.invalid/private"},
}

def archive(binary=b"test-binary", name="speedtest"):
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream,mode="w:gz") as output:
        info=tarfile.TarInfo(name);info.size=len(binary)
        output.addfile(info,io.BytesIO(binary))
    return stream.getvalue()

class OoklaTests(unittest.TestCase):
    def test_archive_checks(self):
        data=archive()
        self.assertEqual(binary_from_archive(data,"linux-x86_64.tgz",hashlib.sha256(data).hexdigest()),b"test-binary")
        with self.assertRaises(OoklaError):
            binary_from_archive(data,"linux-x86_64.tgz","0"*64)
        bad=archive(name="../../speedtest")
        with self.assertRaises(OoklaError):
            binary_from_archive(bad,"linux-x86_64.tgz",hashlib.sha256(bad).hexdigest())
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,"w") as output: output.writestr("speedtest.exe",b"windows")
        zipped=buf.getvalue()
        self.assertEqual(binary_from_archive(zipped,"win64.zip",hashlib.sha256(zipped).hexdigest()),b"windows")

    def test_install_verified_and_no_system_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            client=Ookla(tmp);data=archive()
            with patch("mintmonitor.ookla.shutil.which",return_value=None),patch("mintmonitor.ookla.artifact",return_value=("linux-x86_64.tgz",hashlib.sha256(data).hexdigest())),patch("mintmonitor.ookla.fetch_archive",return_value=data) as fetch,patch("mintmonitor.ookla.official_binary",return_value=True):
                client.install()
                client.install()
                self.assertEqual(fetch.call_count,1)
                self.assertEqual(client.path.read_bytes(),b"test-binary")
                self.assertTrue(client.ready())
                self.assertTrue(client.path.is_relative_to(Path(tmp)))
            client.path.unlink();client._binary=None
            with patch("mintmonitor.ookla.shutil.which",return_value=None),patch("mintmonitor.ookla.artifact",return_value=("linux-x86_64.tgz","0"*64)),patch("mintmonitor.ookla.fetch_archive",return_value=data),self.assertRaises(OoklaError):
                client.install()
            self.assertFalse(client.path.exists())

    def test_reuse_official_cli_not_other_speedtest(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli=Path(tmp)/"existing-speedtest";cli.write_text("mock")
            client=Ookla(tmp)
            with patch("mintmonitor.ookla.shutil.which",return_value=str(cli)),patch("mintmonitor.ookla.official_binary",return_value=False):
                self.assertIsNone(client.detect())
            with patch("mintmonitor.ookla.shutil.which",return_value=str(cli)),patch("mintmonitor.ookla.official_binary",return_value=True),patch("mintmonitor.ookla.fetch_archive") as fetch:
                client.install();fetch.assert_not_called()
                self.assertEqual(client.detect(),str(cli))

    def test_result_units_and_privacy(self):
        value=normalize(RESULT)
        self.assertEqual(value["download_mbps"],100)
        self.assertEqual(value["upload_mbps"],25)
        self.assertEqual(value["latency_ms"],23.15)
        self.assertEqual(value["jitter_ms"],3.5)
        self.assertNotIn("192.0.2.1",json.dumps(value))
        self.assertNotIn("example.invalid",json.dumps(value))
        self.assertIsNone(normalize({"type":"result","download":{"bandwidth":float("inf")}})["download_mbps"])

    def test_bound_route_and_private_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            client=Ookla(tmp);cli=Path(tmp)/"speedtest";cli.touch();client._binary=str(cli)
            c=Connection.parse({"id":"mint","interface":"192.168.12.2"})
            with patch.dict(os.environ,{"MINT_PASSWORD":"test-secret"}),patch("mintmonitor.ookla.subprocess.run",return_value=SimpleNamespace(returncode=0,stdout=json.dumps(RESULT))) as run:
                self.assertEqual(client.test(c)["download_mbps"],100)
                args=run.call_args.args[0]
                self.assertIn("--ip=192.168.12.2",args)
                self.assertIn("--format=json",args)
                self.assertNotIn("MINT_PASSWORD",run.call_args.kwargs["env"])
                self.assertEqual(run.call_args.kwargs["timeout"],120)

class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=str(Path(self.tmp.name)/"db")
        self.c=Connection.parse({"id":"mint"})
        self.settings=Settings((self.c,),self.db,60,30,"127.0.0.1",8080,"admin","dashboard-password","",None,None,"","")
        self.storage=Storage(self.db)
        self.monitor=Monitor(self.settings,self.storage)
    def tearDown(self):
        self.tmp.cleanup()
    def config(self,**changes):
        return {"provider":"ookla","automatic":True,"interval":21600,"accept_ookla":True,"confirm":True,**changes}
    def wait(self):
        for _ in range(100):
            if not self.monitor.speed_status(self.c):return
            time.sleep(.01)
        self.fail("Test did not finish")
    def test_settings_consent_and_bounds(self):
        with patch.object(self.monitor.ookla,"install") as install:
            for payload in (self.config(accept_ookla=False),self.config(interval=300),self.config(interval=True),self.config(provider="unknown"),self.config(confirm=False)):
                with self.assertRaises(ValueError):self.monitor.configure_speed(self.c,payload)
            install.assert_not_called()
            self.assertEqual(self.monitor.start_speed(self.c,manual=True),"disabled")
            self.assertIsNone(self.storage.speed_settings("mint"))
    def test_automatic_manual_persistence_and_cooldown(self):
        with patch.object(self.monitor.ookla,"install"),patch.object(self.monitor.ookla,"ready",return_value=True),patch.object(self.monitor.ookla,"test",return_value=normalize(RESULT)) as test:
            status=self.monitor.configure_speed(self.c,self.config())
            self.assertEqual(status["speed_provider"],"ookla")
            self.assertTrue(status["speed_automatic"])
            self.assertEqual(self.monitor.start_speed(self.c),"started")
            self.wait()
            self.assertEqual(self.storage.latest("speeds","mint")["download_mbps"],100)
            self.assertEqual(self.monitor.start_speed(self.c),"not_due")
            self.assertEqual(self.monitor.start_speed(self.c,manual=True),"cooldown")
            self.assertEqual(test.call_count,1)
            self.assertGreater(self.monitor.speed_info(self.c)["speed_next"],time.time())
            self.monitor.configure_speed(self.c,self.config(automatic=False))
            self.assertEqual(self.monitor.start_speed(self.c),"not_due")
            self.assertIsNone(self.monitor.speed_info(self.c)["speed_next"])
            self.assertFalse(self.storage.speed_settings("mint")["automatic"])
            self.monitor.configure_speed(self.c,self.config(provider="off",accept_ookla=False))
            self.assertEqual(self.monitor.start_speed(self.c,manual=True),"disabled")
            self.assertFalse(self.storage.speed_settings("mint")["ookla_accepted"])
        new=Monitor(self.settings,Storage(self.db))
        self.assertEqual(new.speed_config(self.c)["provider"],"off")
    def test_failed_install_does_not_persist(self):
        with patch.object(self.monitor.ookla,"install",side_effect=OoklaError("checksum mismatch")):
            with self.assertRaises(OoklaError):self.monitor.configure_speed(self.c,self.config())
        self.assertIsNone(self.storage.speed_settings("mint"))
