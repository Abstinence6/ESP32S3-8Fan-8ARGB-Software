import unittest
import json
import zlib
from pc_app.portable_metadata import (
    MetadataSync, capture, encode, decode, crc, fingerprint, LAST_SYNC,
    PREVIOUS, CAPACITY, RAW_MAX, CHUNK,
)


class Settings:
    def __init__(self, values=None):self.values=dict(values or {})
    def value(self,key,default=""):return self.values.get(key,default)
    def setValue(self,key,value):self.values[key]=value
    def sync(self):pass


class FakeDevice:
    def __init__(self,payload=b""):
        self.data=payload;self.pending=None;self.out=[];self.writes=0
    def send(self,line):
        self.out.append(line);return True
    def respond(self,sync):
        while self.out:
            line=self.out.pop(0);words=line.split()
            assert len(line)<240
            if line=="META?":
                answer=f"META STATE {len(self.data)} {crc(self.data)}"
            elif words[1]=="READ":
                checksum,offset=map(int,words[2:])
                assert checksum==crc(self.data)
                answer=f"META DATA {checksum} {offset} {self.data[offset:offset+CHUNK].hex()}"
            elif words[1]=="BEGIN":
                base,length,checksum=map(int,words[2:])
                if base!=crc(self.data):
                    answer="ERR META invalid/conflict/NVS"
                else:
                    self.pending=(length,checksum,bytearray())
                    answer=f"META ACK {checksum} 0"
            elif words[1]=="CHUNK":
                checksum,offset=map(int,words[2:4])
                length,c,buffer=self.pending
                assert checksum==c and offset==len(buffer)
                buffer.extend(bytes.fromhex(words[4]))
                answer=f"META ACK {checksum} {len(buffer)}"
            elif words[1]=="COMMIT":
                length,c,buffer=self.pending
                assert int(words[2])==c and len(buffer)==length and crc(buffer)==c
                if bytes(buffer)!=self.data:self.writes+=1
                self.data=bytes(buffer);self.pending=None
                answer=f"OK META_SAVED {c}"
            else:raise AssertionError(line)
            sync.handle_line(answer)


class PortableMetadataTests(unittest.TestCase):
    def test_roundtrip_and_secret_exclusion(self):
        s=Settings({"channelNames/FAN/1":"Передній кулер",
                    "installedChannelMaskV1":127,"installedArgbMaskV1":48,
                    "wifiPassword":"secret","source1":"CPU-specific",
                    "fanGroupsV1":json.dumps({"version":1,"groups":[{"name":"Вдув","channels":[1,2]}]})})
        obj=capture(s);data=encode(obj)
        self.assertEqual(decode(data),obj)
        self.assertNotIn("secret",zlib.decompress(data).decode())
        self.assertNotIn("source1",obj["settings"])
        self.assertEqual(obj["settings"]["channelNames/FAN/1"],"Передній кулер")
        self.assertEqual(obj["settings"]["installedArgbMaskV1"],"48")
        obj["settings"]["badKey"]="unexpected"
        with self.assertRaises(ValueError):encode(obj)
        for bad in (b"",b"x"* (CAPACITY+1),zlib.compress(b"x"*(RAW_MAX+1)),data+b"x",data[:-1]):
            with self.assertRaises(ValueError):decode(bad)

    def test_migrate_save_read_and_debounce(self):
        t=[0.];s=Settings({"channelNames/FAN/1":"My fan"});device=FakeDevice()
        statuses=[]
        sync=MetadataSync(device.send,s,lambda obj:s.values.update(obj["settings"]),
                          lambda *a:statuses.append(a),lambda:t[0])
        sync.set_supported(True);device.respond(sync)
        self.assertEqual(device.writes,0)
        self.assertEqual(sync.base,0)
        sync.tick();self.assertEqual(device.out,[])
        sync.save();device.respond(sync)
        self.assertEqual(device.writes,1)
        self.assertEqual(decode(device.data)["settings"]["channelNames/FAN/1"],"My fan")
        self.assertEqual(s.value(LAST_SYNC),fingerprint(device.data))
        s.setValue("channelNames/FAN/1","new")
        t[0]=5.;sync.tick()
        t[0]=8.;sync.tick();self.assertEqual(device.out,[])
        t[0]=16.;sync.tick();device.respond(sync)
        self.assertEqual(device.writes,2)
        sync.tick();self.assertEqual(device.out,[])
        other=Settings()
        restored=MetadataSync(device.send,other,lambda o:other.values.update(o["settings"]),lambda *a:None,lambda:t[0])
        restored.set_supported(True);device.respond(restored)
        self.assertEqual(other.value("channelNames/FAN/1"),"new")
        self.assertTrue(other.value(PREVIOUS))
        self.assertEqual(device.writes,2)

    def test_offline_conflict_requires_explicit_action(self):
        s=Settings()
        device=FakeDevice(encode(capture(s)))
        sync=MetadataSync(device.send,s,lambda o:s.values.update(o["settings"]),lambda *a:None)
        sync.set_supported(True);device.respond(sync)
        sync.reset()
        s.setValue("channelNames/FAN/1","offline")
        sync.set_supported(True);device.respond(sync)
        self.assertFalse(sync.auto)
        self.assertEqual(s.value("channelNames/FAN/1"),"offline")
        sync.tick();self.assertEqual(device.out,[])
        sync.save();device.respond(sync)
        self.assertEqual(decode(device.data)["settings"]["channelNames/FAN/1"],"offline")
        self.assertTrue(sync.auto)

    def test_remote_web_update_refreshes_connected_desktop(self):
        t=[0.];s=Settings();device=FakeDevice(encode(capture(s)))
        permitted=[True]
        sync=MetadataSync(device.send,s,lambda o:s.values.update(o["settings"]),lambda *a:None,
                          lambda:t[0],can_refresh=lambda:permitted[0])
        sync.set_supported(True);device.respond(sync)
        previous=sync.base
        browser=Settings({"channelNames/FAN/1":"web-edited"})
        device.data=encode(capture(browser))
        permitted[0]=False;t[0]=5.;sync.tick()
        self.assertEqual(device.out,[])
        permitted[0]=True;sync.tick();device.respond(sync)
        self.assertEqual(s.value("channelNames/FAN/1"),"web-edited")
        self.assertNotEqual(sync.base,previous)
        self.assertTrue(sync.auto)
        self.assertEqual(device.writes,0)
        t[0]=10.;sync.tick()
        s.setValue("channelNames/FAN/1","local-draft")
        device.data=encode(capture(Settings({"channelNames/FAN/1":"web-2"})))
        device.respond(sync)
        self.assertEqual(s.value("channelNames/FAN/1"),"local-draft")
        self.assertFalse(sync.auto)
        self.assertEqual(device.writes,0)

    def test_first_web_save_detected_on_empty_connected_desktop(self):
        t=[0.];s=Settings();device=FakeDevice()
        sync=MetadataSync(device.send,s,lambda o:s.values.update(o["settings"]),lambda *a:None,lambda:t[0])
        sync.set_supported(True);device.respond(sync)
        device.data=encode(capture(Settings({"channelNames/ARGB/2":"bar"})))
        t[0]=5.;sync.tick();device.respond(sync)
        self.assertEqual(s.value("channelNames/ARGB/2"),"bar")
        self.assertTrue(sync.auto)

    def test_bad_read_and_conflicting_write_never_auto_retry(self):
        s=Settings();device=FakeDevice(encode(capture(s)));applied=[]
        sync=MetadataSync(device.send,s,applied.append,lambda *a:None)
        sync.set_supported(True);device.out.clear()
        sync.handle_line(f"META STATE {len(device.data)} {crc(device.data)}")
        sync.handle_line(f"META DATA {crc(device.data)} 1 00")
        self.assertFalse(sync.auto)
        self.assertEqual(applied,[])
        self.assertIsNone(sync.base)
        device.out.clear();sync.read();device.respond(sync)
        s.setValue("channelNames/ARGB/3","bar")
        device.data=encode(capture(Settings({"channelNames/FAN/1":"another device"})))
        sync.save();device.respond(sync)
        self.assertFalse(sync.auto)
        self.assertIsNone(sync.base)
        sync.tick();self.assertEqual(device.out,[])
