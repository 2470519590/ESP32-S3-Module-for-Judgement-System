"""Check the slave emulator's identity, ACK correlation and payload encoding."""
import unittest
import struct
from business import Slaves, token


class SlaveTests(unittest.TestCase):
    def test_four_uid_announcements_reconstruct(self):
        slave=Slaves()
        frames=slave.on_frame(0x120,b'\x55')
        self.assertEqual(len(frames),16)
        uid_parts={}
        for ident,data in frames:
            self.assertEqual(ident,0x121)
            uid_parts.setdefault(int.from_bytes(data[5:],'little'),{})[data[1]]=data[2:5]
        self.assertEqual(len(uid_parts),4)
        for tok,parts in uid_parts.items():
            self.assertEqual(token(b''.join(parts[i] for i in range(4))),tok)

    def test_hit_duplicate_requires_one_unique_ack(self):
        s=Slaves()
        for i in range(10):frames=s.hit(1,i)
        self.assertEqual(len(frames),2)
        self.assertEqual(frames[0],frames[1])
        self.assertEqual(s.counts['hit_duplicate_sent'],1)
        s.nodes[1]=s.uids[0]
        seq=frames[0][1][:1]
        s.on_frame(0x13a,seq);s.on_frame(0x13a,seq)
        self.assertEqual(s.counts['hit_unique_acked'],1)
        self.assertEqual(s.counts['hit_ack_frames'],2)

    def test_measurements_and_control_echo(self):
        s=Slaves()
        self.assertEqual(s.on_frame(0x332,b'')[0],(0x333,struct.pack('<HHI',24000,1000,24000)))
        data=b'\x01\x42'+bytes(6)
        self.assertEqual(s.on_frame(0x338,data)[0],(0x339,b'\x01\x42\x00\x01'+bytes(4)))
        self.assertEqual(s.on_frame(0x331,bytes(8)),[])


if __name__=='__main__':unittest.main()
