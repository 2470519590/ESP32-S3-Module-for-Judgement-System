"""Run the actual CLI handlers and penalty recorder with UDP/file fixtures."""
import json
from pathlib import Path
import struct
import tempfile
import unittest
from test_server_cli import CliServer, MAGIC, V2, decode


class Socket:
    def __init__(self):
        self.sent = []

    def sendto(self, frame, peer):
        self.sent.append((frame, peer))


class CliRuleTests(unittest.TestCase):
    def test_selftest_status(self):
        server=CliServer(Socket(),5006)
        packet=bytes.fromhex('545202120100010f0001')
        server.record_packet(packet,('127.0.0.1',5005))
        self.assertEqual(server.last_selftest[1],(0,1,15,0,1))
        self.assertIn('result=1',decode(packet))
    def test_emergency_mode_is_visible(self):
        server = CliServer(Socket(), 5006)
        packet = struct.pack("<HBBBBBBB", MAGIC, V2, 0x11, 1, 1, 1, 0, 0)
        server.record_packet(packet, ("127.0.0.1", 5005))
        self.assertEqual(server.last_mode[1], (1, 1, 0, 0))
        self.assertIn("EMERGENCY=ON", server.format_robot_state(1))
        self.assertIn("emergency=1", decode(packet))
    def test_retired_commands_are_not_sent(self):
        sock = Socket()
        server = CliServer(sock, 5006, ui_message=lambda _: None)
        server.command("revive 1")
        server.command("yellow 1")
        self.assertEqual(sock.sent, [])

    def test_cumulative_penalty_duplicate_and_round_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "penalties.jsonl"
            server = CliServer(Socket(), 5006, penalty_log=log)
            for damage in (0, 10, 10, 20, 0, 10):
                server.record_packet(struct.pack("<HBBBIBBB", MAGIC, V2, 0x10, 1,
                                                 damage, 3, 0, 0), ("127.0.0.1", 5005))
            records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["overheat_damage"] for r in records], [0, 10, 20, 0, 10])
            self.assertEqual(server.last_penalty[1][0], 10)
            self.assertFalse(server.sock.sent)  # display/record only, no second HP write


if __name__ == "__main__":
    unittest.main(verbosity=2)
