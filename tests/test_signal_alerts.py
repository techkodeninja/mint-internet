import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from mintmonitor import monitor
from mintmonitor.config import Settings


def reading(status="available", **bands):
    return {"online": True, "public_ip": None, "gateway": {"status": status, "signal": bands}}


class SignalWatchTests(unittest.TestCase):
    def test_alerts_once_per_drop_and_respects_cooldown(self):
        watch = monitor.SignalWatch(-110, 0, 5)
        weak = reading(**{"5g": {"rsrp": -115.0, "sinr": 4.0}})
        good = reading(**{"5g": {"rsrp": -95.0, "sinr": 12.0}})
        self.assertEqual(watch.check(weak, 0),
                         [("weak_signal", "Weak 5G signal: RSRP -115 dBm (threshold -110 dBm).")])
        self.assertEqual(watch.check(weak, 600), [])
        self.assertEqual(watch.check(good, 700), [])
        self.assertEqual(len(watch.check(weak, 800)), 1)
        watch.check(good, 850)
        self.assertEqual(watch.check(weak, 900), [])  # inside the cooldown

    def test_missing_data_does_not_clear_or_raise(self):
        watch = monitor.SignalWatch(-110, 0, 0)
        weak = reading(**{"4g": {"rsrp": -80.0, "sinr": -3.0}})
        self.assertEqual(len(watch.check(weak, 0)), 1)
        self.assertEqual(watch.check(reading("unavailable"), 1), [])
        self.assertEqual(watch.check(reading(**{"4g": {"rsrp": -80.0, "sinr": None}}), 2), [])
        self.assertEqual(watch.check(weak, 3), [])


class SignalSettingsTests(unittest.TestCase):
    def load(self, **env):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text(json.dumps({"connections": [{"id": "home", "name": "Home"}]}))
            env = {"MINT_CONFIG": str(config), "MINT_DB": str(Path(directory) / "m.sqlite3"),
                   "MINT_PASSWORD": "local-test-password", **env}
            with mock.patch.dict(os.environ, env, clear=True):
                return Settings.load()

    def test_off_by_default_and_blank_values_use_defaults(self):
        settings = self.load(MINT_SIGNAL_ALERTS="", MINT_RSRP_THRESHOLD="")
        self.assertEqual((settings.signal_alerts, settings.rsrp_threshold, settings.signal_cooldown),
                         (False, -110, 5))

    def test_reads_and_validates(self):
        settings = self.load(MINT_SIGNAL_ALERTS="1", MINT_SINR_THRESHOLD="-5")
        self.assertEqual((settings.signal_alerts, settings.sinr_threshold), (True, -5))
        with self.assertRaises(ValueError):
            self.load(MINT_RSRP_THRESHOLD="5")
