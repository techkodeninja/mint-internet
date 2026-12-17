import socket
import unittest
from http.server import BaseHTTPRequestHandler
from unittest import mock

from mintmonitor.server import Server


class ServerBindTests(unittest.TestCase):
    def test_binds_without_a_name_lookup(self):
        with mock.patch.object(socket, "getfqdn", side_effect=AssertionError("name lookup")):
            with Server(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
                self.assertEqual(server.server_name, "127.0.0.1")
                self.assertGreater(server.server_port, 0)
