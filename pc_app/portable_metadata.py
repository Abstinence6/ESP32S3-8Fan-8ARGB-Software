"""Controller-owned portable hardware metadata.

Compressed bounded JSON, not executable firmware settings. Desktop validates
the entire payload before updating its cache; applied curves, GPIO roles,
safety, and live effects still belong to their native firmware commands.
"""
from __future__ import annotations
import hashlib
import json
import time
import zlib

try:
    from .case_geometry import CaseGeometry, KEY as GEOMETRY
    from .case_layout import (KEY as XY, FAN_SIZES_MM, loads as xy_loads,
                              dumps as xy_dumps, validate_installed_mask)
    from .fan_groups import loads as group_loads, dumps as group_dumps
    from .tach_health import load_references, dump_references
    from .protocol import validate_curve
except ImportError:
    from case_geometry import CaseGeometry, KEY as GEOMETRY
    from case_layout import (KEY as XY, FAN_SIZES_MM, loads as xy_loads,
                             dumps as xy_dumps, validate_installed_mask)
    from fan_groups import loads as group_loads, dumps as group_dumps
    from tach_health import load_references, dump_references
    from protocol import validate_curve

CAPACITY=4096
CHUNK=96
RAW_MAX=16384
LAST_SYNC="portableMetaLastSyncV1"
PREVIOUS="portableMetaPreviousV1"
SLOTS=tuple((kind,ch) for kind in ("FAN","ARGB") for ch in range(1,9))
KEYS={GEOMETRY,XY,"caseFanSizesV1","caseGroupNamesV28","fanGroupsV1",
      "installedChannelMaskV1","installedArgbMaskV1","fanHealthRefsV1",
      "customCurves",*(f"channelNames/{kind}/{ch}" for kind,ch in SLOTS)}


def compact(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"))


def _names(values, count, limit):
    if (not isinstance(values,list) or len(values)!=count or
        any(type(v) is not str or len(v)>limit or any(ord(c)<32 for c in v) for v in values)):
        raise ValueError("Invalid names")
    return values


def validate(obj):
    """Canonicalize using the existing independent geometry/group validators."""
    if not isinstance(obj,dict) or set(obj)!={"version","settings"} or type(obj["version"]) is not int or obj["version"]!=1:
        raise ValueError("Unsupported portable metadata")
    v=obj["settings"]
    if not isinstance(v,dict) or set(v)!=KEYS:
        raise ValueError("Unexpected portable metadata keys")
    if any(type(x) is not str or len(x)>RAW_MAX for x in v.values()):
        raise ValueError("Invalid metadata value")
    clean=dict(v)
    sizes=json.loads(v["caseFanSizesV1"])
    if not isinstance(sizes,list) or len(sizes)!=8 or any(type(x) is not int or x not in FAN_SIZES_MM for x in sizes):
        raise ValueError("Invalid fan sizes")
    clean["caseFanSizesV1"]=compact(sizes)
    xy=xy_loads(v[XY])
    clean[XY]=xy_dumps(xy)
    clean[GEOMETRY]=CaseGeometry.loads(v[GEOMETRY],sizes).dumps()
    clean["caseGroupNamesV28"]=compact(_names(json.loads(v["caseGroupNamesV28"]),8,48))
    clean["fanGroupsV1"]=group_dumps(group_loads(v["fanGroupsV1"]))
    clean["fanHealthRefsV1"]=dump_references(load_references(v["fanHealthRefsV1"]))
    for key in ("installedChannelMaskV1","installedArgbMaskV1"):
        clean[key]=str(validate_installed_mask(v[key]))
    names=_names([v[f"channelNames/{kind}/{ch}"] for kind,ch in SLOTS],16,32)
    for (kind,ch),name in zip(SLOTS,names):
        clean[f"channelNames/{kind}/{ch}"]=name
    curves=json.loads(v["customCurves"])
    if not isinstance(curves,list) or len(curves) not in (0,8):
        raise ValueError("Invalid custom profile")
    for curve in curves:
        if (not isinstance(curve,list) or len(curve)!=5 or
            any(not isinstance(p,list) or len(p)!=2 or any(type(x) is not int for x in p) for p in curve) or
            not validate_curve(curve)):
            raise ValueError("Invalid custom curve")
    clean["customCurves"]=compact(curves)
    return {"version":1,"settings":clean}


def capture(settings):
    """Snapshot only portable, non-secret device metadata, not host policies."""
    get=lambda k,d="": str(settings.value(k,d))
    fan_mask=get("installedChannelMaskV1",255)
    sizes=get("caseFanSizesV1",compact([120]*8))
    xy=xy_loads(get(XY))
    geometry=get(GEOMETRY)
    if not geometry:
        geometry=CaseGeometry.load("",xy["positions"],json.loads(sizes)).dumps()
    v={GEOMETRY:geometry,XY:xy_dumps(xy),"caseFanSizesV1":sizes,
       "caseGroupNamesV28":get("caseGroupNamesV28",compact([f"Група {i:02d}" for i in range(1,9)])),
       "fanGroupsV1":get("fanGroupsV1"),"fanHealthRefsV1":get("fanHealthRefsV1"),
       "installedChannelMaskV1":fan_mask,"installedArgbMaskV1":get("installedArgbMaskV1",fan_mask),
       "customCurves":get("customCurves","[]")}
    for kind,ch in SLOTS:
        key=f"channelNames/{kind}/{ch}"
        v[key]=" ".join(get(key).splitlines()).strip()[:32].rstrip()
    return validate({"version":1,"settings":v})


def encode(obj):
    raw=compact(validate(obj)).encode("utf-8")
    if len(raw)>RAW_MAX:raise ValueError("Metadata exceeds raw size limit")
    payload=zlib.compress(raw,6)
    if not 0<len(payload)<=CAPACITY or not crc(payload):
        raise ValueError("Metadata exceeds ESP32 capacity")
    return payload


def decode(payload):
    if not isinstance(payload,bytes) or not 0<len(payload)<=CAPACITY:
        raise ValueError("Invalid compressed metadata size")
    try:
        inflater=zlib.decompressobj()
        raw=inflater.decompress(payload,RAW_MAX+1)
        if len(raw)>RAW_MAX or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
            raise ValueError("Invalid or oversized metadata stream")
        return validate(json.loads(raw.decode("utf-8")))
    except (zlib.error, UnicodeError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise ValueError("Invalid ESP32 metadata") from exc


def crc(data):
    return zlib.crc32(data)&0xffffffff


def fingerprint(data):
    return hashlib.sha256(compact(decode(data)).encode("utf-8")).hexdigest()


class MetadataSync:
    """One acknowledged chunk in flight; device wins on clean/new-PC connect.

    Offline edits after a previous verified synchronization require an
    explicit read or write choice. No stale automatic writes after failures.
    """
    def __init__(self,send,settings,apply,notify,clock=time.monotonic,*,can_refresh=lambda:True):
        self.send=send;self.settings=settings;self.apply=apply
        self.notify=notify;self.clock=clock;self.can_refresh=can_refresh
        self.supported=False;self.phase=None;self.base=None;self.baseline=None
        self.candidate=None;self.changed_at=0.;self.last_write=float("-inf")
        self.deadline=0.;self.payload=b"";self.expected=0;self.remote_size=0
        self.remote_crc=0;self.auto=False;self.start_local=None
        self.status="Макет: локальний кеш"
        self.next_probe=0.;self.watch_empty=False;self.empty_local=None;self.probing=False

    def _local(self):
        return encode(capture(self.settings))

    def _safe_local(self):
        try:return self._local()
        except (ValueError,TypeError,KeyError,OverflowError,RecursionError):return None

    def _status(self,message):
        self.status=message
        self.notify(message,self.supported and self.phase is None,
                    self.supported and self.phase is None and self.base is not None)

    def reset(self):
        self.supported=False;self.phase=None;self.base=None;self.baseline=None
        self.candidate=None;self.payload=b"";self.auto=False
        self.watch_empty=False;self.probing=False
        self._status("Макет: локальний кеш · ESP32 не підключено")

    def set_supported(self,value):
        value=bool(value)
        if not value:
            if self.supported:self.reset()
            self._status("Макет: локальний кеш · потрібна сумісна прошивка")
        elif not self.supported:
            self.supported=True
            self.read(automatic=True)

    def _send(self,command):
        self.deadline=self.clock()+6.
        if not self.send(command):
            self._fail("З'єднання втрачено")
            return False
        return True

    def _fail(self,message,*,keep_base=False):
        self.phase=None;self.auto=False;self.baseline=None;self.candidate=None
        self.watch_empty=False;self.probing=False
        if not keep_base:self.base=None
        self._status("Макет: "+message+" · перевір зчитування ESP32")

    def read(self,automatic=False):
        if not self.supported or self.phase is not None:return
        self.auto=False;self.base=None;self.baseline=None
        self.watch_empty=False;self.probing=False
        self.start_local=self._safe_local();self.automatic_read=automatic
        self.phase="query";self.payload=b""
        self._status("Макет: зчитування ESP32…")
        self._send("META?")

    def save(self):
        if not self.supported or self.phase is not None or self.base is None:return
        data=self._safe_local()
        if data is None:
            self._fail("некоректні або завеликі локальні дані",keep_base=True);return
        self.payload=data;self.remote_crc=crc(data);self.expected=0
        self.phase="ack";self.auto=False;self.watch_empty=False;self.probing=False
        self._status("Макет: запис ESP32…")
        self._send(f"META BEGIN {self.base} {len(data)} {self.remote_crc}")

    def _mark(self,data):
        self.settings.setValue(LAST_SYNC,fingerprint(data))
        self.settings.sync()
        self.baseline=data;self.candidate=None;self.auto=True
        self.watch_empty=False;self.probing=False;self.next_probe=self.clock()+4.

    def _accept(self):
        if len(self.payload)!=self.remote_size or crc(self.payload)!=self.remote_crc:
            raise ValueError("Readback checksum mismatch")
        obj=decode(self.payload)
        remote=encode(obj)
        current=self._safe_local()
        if self.probing and not self.can_refresh():
            # A modal editor/drag began while data was in flight. Keep the
            # old revision and re-probe after the edit instead of replacing it.
            self.phase=None;self.probing=False;self.next_probe=self.clock()+4.
            return
        self.base=self.remote_crc;self.phase=None
        if current!=self.start_local:
            self._fail("локальні дані змінено під час зчитування",keep_base=True);return
        last=str(self.settings.value(LAST_SYNC,""))
        if (self.automatic_read and last and current is not None and
            fingerprint(current)!=last and fingerprint(current)!=fingerprint(remote)):
            self._fail("є незбережені офлайн-зміни; обери Зчитати або Зберегти",keep_base=True);return
        if current is None or fingerprint(current)!=fingerprint(remote):
            if current is not None:self.settings.setValue(PREVIOUS,current.hex())
            self.apply(obj)
        current=self._local()
        self._mark(current)
        self._status("Макет: синхронізовано з ESP32")

    def _chunk(self):
        self._send(f"META READ {self.remote_crc} {len(self.payload)}")

    def handle_line(self,line):
        if not line.startswith(("META ","ERR META","OK META_")):return False
        if self.phase is None:return True
        try:
            fields=line.split()
            if line.startswith("ERR META"):
                self._fail("ESP32 відхилив операцію (конфлікт або NVS)");return True
            if fields[:2]==["META","STATE"] and len(fields)==4 and self.phase in ("query","verify","probe"):
                size,checksum=map(int,fields[2:])
                if not 0<=size<=CAPACITY or not 0<=checksum<=0xffffffff or bool(size)!=bool(checksum):
                    raise ValueError("Invalid metadata state")
                if self.phase=="probe":
                    self.phase=None;self.next_probe=self.clock()+4.
                    if checksum==self.base:return True
                    current=self._safe_local()
                    if (current!=self.start_local or
                        self.auto and current!=self.baseline or
                        self.watch_empty and current!=self.empty_local):
                        self.base=checksum
                        self._fail("макет змінено в браузері та на ПК; обери Зчитати або Зберегти",keep_base=True)
                        return True
                    if not size:
                        self.base=0
                        self._fail("ESP32 не містить макета",keep_base=True);return True
                    if not self.can_refresh():return True
                    self.automatic_read=True;self.probing=True
                    self.remote_size=size;self.remote_crc=checksum
                    self.payload=b"";self.phase="data";self._chunk()
                    return True
                if self.phase=="verify":
                    if size!=len(self.payload) or checksum!=self.remote_crc:
                        raise ValueError("Save verification failed")
                    self.base=checksum;self.phase=None;self.last_write=self.clock()
                    self._mark(self.payload);self._status("Макет: збережено в NVS ESP32")
                elif not size:
                    self.base=0;self.phase=None
                    self.watch_empty=True;self.empty_local=self._safe_local();self.next_probe=self.clock()+4.
                    self._status("Макет: ESP32 порожній · натисни Зберегти в ESP")
                else:
                    self.remote_size=size;self.remote_crc=checksum
                    self.payload=b"";self.phase="data";self._chunk()
                return True
            if fields[:2]==["META","DATA"] and len(fields)==5 and self.phase=="data":
                checksum,offset=map(int,fields[2:4])
                token=fields[4]
                if len(token)>CHUNK*2 or any(c not in "0123456789abcdefABCDEF" for c in token):
                    raise ValueError("Invalid metadata chunk")
                chunk=bytes.fromhex(token)
                if checksum!=self.remote_crc or offset!=len(self.payload) or len(chunk)!=min(CHUNK,self.remote_size-offset):
                    raise ValueError("Unexpected metadata chunk")
                self.payload+=chunk
                if len(self.payload)==self.remote_size:self._accept()
                else:self._chunk()
                return True
            if fields[:2]==["META","ACK"] and len(fields)==4 and self.phase=="ack":
                checksum,offset=map(int,fields[2:])
                if checksum!=self.remote_crc or offset!=self.expected:
                    raise ValueError("Unexpected metadata acknowledgement")
                if offset==len(self.payload):
                    self.phase="commit";self._send(f"META COMMIT {checksum}")
                else:
                    part=self.payload[offset:offset+CHUNK]
                    self.expected=offset+len(part)
                    self._send(f"META CHUNK {checksum} {offset} {part.hex()}")
                return True
            if fields[:2]==["OK","META_SAVED"] and len(fields)==3 and self.phase=="commit" and int(fields[2])==self.remote_crc:
                self.phase="verify";self._send("META?");return True
            raise ValueError("Unexpected metadata response")
        except (ValueError,TypeError,KeyError,OverflowError,RecursionError,RuntimeError):
            self._fail("помилка перевірки даних або відповіді ESP32")
            return True

    def restore_previous(self):
        if self.phase is not None:return
        try:
            old=bytes.fromhex(str(self.settings.value(PREVIOUS,"")))
            obj=decode(old)
            current=self._safe_local()
            self.apply(obj)
            if current is not None:self.settings.setValue(PREVIOUS,current.hex())
            self.settings.sync()
            self.auto=False;self.baseline=None;self.candidate=None
            self.watch_empty=False
            self._status("Макет: попередню локальну копію відновлено · збережи вручну")
        except (ValueError,TypeError,KeyError,OverflowError,RecursionError,RuntimeError):
            self._fail("не вдалося відновити попередню копію",keep_base=True)

    def tick(self):
        if not self.supported:return
        now=self.clock()
        if self.phase is not None:
            if now>=self.deadline:self._fail("тайм-аут обміну")
            return
        if self.watch_empty and not self.auto:
            current=self._safe_local()
            if current!=self.empty_local:
                self.watch_empty=False
                self._status("Макет: локальна чернетка · збережи в ESP вручну")
            elif now>=self.next_probe and self.can_refresh():
                self.start_local=current;self.phase="probe";self._send("META?")
            return
        if not self.auto:return
        current=self._safe_local()
        if current is None:
            self._fail("локальні дані не пройшли перевірку",keep_base=True);return
        if current==self.baseline:
            self.candidate=None
            if now>=self.next_probe and self.can_refresh():
                self.start_local=current;self.phase="probe";self._send("META?")
            return
        if current!=self.candidate:
            self.candidate=current;self.changed_at=now
            self._status("Макет: зміни очікують запису ESP32")
        elif now-self.changed_at>=2. and now-self.last_write>=15.:
            self.save()
