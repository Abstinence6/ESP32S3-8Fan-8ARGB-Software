import unittest
from pc_app.lan_control import proof,pack_record,Decoder,usb_only
class LanTests(unittest.TestCase):
    def test_fragmentation_and_replay(self):
        key=b"k"*32;nonce=b"n"*32
        packet=pack_record(key,nonce,1,1,b"STATUS\n")
        decoder=Decoder(key,nonce,1)
        self.assertEqual(decoder.feed(packet[:5]),b"")
        self.assertEqual(decoder.feed(packet[5:]),b"STATUS\n")
        with self.assertRaises(OSError):decoder.feed(packet)
    def test_tamper_and_wrong_direction(self):
        key=b"k"*32;nonce=b"n"*32
        packet=bytearray(pack_record(key,nonce,1,1,b"PING\n"))
        packet[7]^=1
        with self.assertRaises(OSError):Decoder(key,nonce,1).feed(packet)
        with self.assertRaises(OSError):Decoder(key,nonce,2).feed(pack_record(key,nonce,1,1,b"PING\n"))
    def test_usb_only_provisioning(self):
        for command in ("LAN KEY OFF","OTA KEY OFF","WIFI SETHEX 00 00","MQTT TX AUTHHEX 00 00"):
            self.assertTrue(usb_only(command))
        for command in ("LAN?","OTA?","WIFI STATUS","MQTT CONFIG?","STATUS","FXGROUP SET 1"):
            self.assertFalse(usb_only(command))
