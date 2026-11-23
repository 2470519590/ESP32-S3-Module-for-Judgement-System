"""Exercise the actual CLI registry and command handler without a network."""
import struct
import unittest

from test_server_cli import (
    CliServer, DeviceEntry, MAGIC, V2, FRAME_ASSIGNMENT,
    FRAME_DEVICE_ANNOUNCE, server_command,
)


class Socket:
    def __init__(self):
        self.sent = []

    def sendto(self, frame, peer):
        self.sent.append((frame, peer))


class ControllerIdentityTests(unittest.TestCase):
    def setUp(self):
        self.socket = Socket()
        self.server = CliServer(self.socket, 5006)
        self.server.ui_message = lambda text: None
        self.device = bytes.fromhex("102030405060")
        self.current = bytes.fromhex("aabbccddeeff")

    def announce(self, controller, robot=1):
        packet = struct.pack("<HBBB6s6sII", MAGIC, V2, FRAME_DEVICE_ANNOUNCE,
                             robot, self.device, controller, 0, 0)
        self.server.record_packet(packet, ("192.168.1.10", 4567))
        return next(iter(self.server.devices.values()))

    def test_announcement_replaces_old_mac_without_downlink(self):
        self.server.devices["10:20:30:40:50:60"] = DeviceEntry(
            "10:20:30:40:50:60", 1, "old", "11:22:33:44:55:66", 0, 0, 0)
        entry = self.announce(self.current)
        self.assertEqual(entry.controller_mac.lower(), "aa:bb:cc:dd:ee:ff")
        self.assertFalse(self.socket.sent)
        self.announce(bytes(6))
        self.assertIsNone(next(iter(self.server.devices.values())).controller_mac)
        self.assertFalse(self.socket.sent)

    def test_assign_never_overwrites_actual_mac_with_legacy_argument(self):
        entry = self.announce(self.current, robot=0)
        server_command(self.server, "assign 1 11:22:33:44:55:66")
        frame, peer = self.socket.sent[-1]
        self.assertEqual(frame[3], FRAME_ASSIGNMENT)
        self.assertEqual(frame[11:17], bytes(6))
        self.assertEqual(peer, ("192.168.1.10", 5006))
        self.assertEqual(entry.controller_mac.lower(), "aa:bb:cc:dd:ee:ff")
        self.announce(self.current)
        server_command(self.server, "reassign 1 2")
        self.assertEqual(self.socket.sent[-1][0][11:17], bytes(6))
        self.assertEqual(next(iter(self.server.devices.values())).controller_mac.lower(),
                         "aa:bb:cc:dd:ee:ff")

    def test_unconnected_device_can_be_numbered_without_controller(self):
        entry = self.announce(bytes(6), robot=0)
        server_command(self.server, "assign 3")
        self.assertEqual(entry.robot_id, 3)
        self.assertIsNone(entry.controller_mac)
        self.assertEqual(self.socket.sent[-1][0][11:17], bytes(6))


if __name__ == "__main__":
    unittest.main(verbosity=2)
