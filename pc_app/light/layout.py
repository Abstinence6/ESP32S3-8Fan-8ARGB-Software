"""Parse and edit only Light's fields in the shared, opaque ESP snapshot."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import re
import zlib

from ..case_geometry import CaseGeometry
from ..case_layout import FAN_SIZES_MM, default_group, loads as load_xy

CAPACITY = 4096
CHUNK = 96
RAW_MAX = 16384
FIELDS = {"geometry", "positions", "sizes", "groups", "group_names", "argb_mask", "argb_names"}
GEOMETRY = "caseGeometryV1"
XY = "caseLayoutV1"
SIZES = "caseFanSizesV1"
GROUP_NAMES = "caseGroupNamesV28"
ARGB_MASK = "installedArgbMaskV1"
ARGB_NAMES = tuple(f"channelNames/ARGB/{ch}" for ch in range(1, 9))
LIGHT_KEYS = {GEOMETRY, XY, SIZES, GROUP_NAMES, ARGB_MASK, *ARGB_NAMES}
FAN = {"plane", "xyz", "rotation", "airflow"}
STRIP = {"xyz", "size", "rotation"}
GROUP = set(default_group())
REVISION = re.compile(r"[0-9a-f]{64}")


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return result


def _invalid_constant(_):
    raise ValueError("Invalid JSON number")


def parse_json(raw, *, exact=False):
    return json.loads(raw, object_pairs_hook=unique_keys, parse_constant=_invalid_constant,
                      parse_float=_roundtrip_float if exact else float)


def _roundtrip_float(raw):
    # Do not silently round a future field when rewriting the containing JSON.
    number = float(raw)
    try:
        if math.isfinite(number) and Decimal(str(number)) == Decimal(raw):
            return number
    except InvalidOperation:
        pass
    raise ValueError("Metadata contains an unrepresentable number.")


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def initial_document():
    """A fresh Light-owned layout; no cooling settings or stored airflow."""
    sizes = [120] * 8
    xy = load_xy("")
    geometry = parse_json(CaseGeometry.load("", xy["positions"], sizes).dumps())
    for fan in geometry["fans"]:
        del fan["airflow"]
    settings = {GEOMETRY: _json(geometry), XY: _json(xy), SIZES: _json(sizes),
                GROUP_NAMES: _json([f"Група {i:02d}" for i in range(1, 9)]), ARGB_MASK: "255",
                **{name: "" for name in ARGB_NAMES}}
    return {"version": 1, "scope": "light", "settings": settings}


def _validate_scope(doc):
    if "scope" not in doc:
        return
    if doc["scope"] != "light":
        raise ValueError("Unsupported portable metadata scope.")
    settings = doc["settings"]
    if (doc.keys() != {"version", "scope", "settings"} or settings.keys() != LIGHT_KEYS
            or any(type(value) is not str for value in settings.values())):
        raise ValueError("Invalid Light-only metadata fields.")
    geometry = parse_json(settings[GEOMETRY], exact=True)
    if (not isinstance(geometry, dict) or geometry.keys() != {"version", "dimensions", "fans", "strips"}
            or type(geometry["version"]) is not int or geometry["version"] != 2
            or not isinstance(geometry["fans"], list) or len(geometry["fans"]) != 8
            or any(not isinstance(row, dict) or row.keys() != FAN - {"airflow"} for row in geometry["fans"])
            or not isinstance(geometry["strips"], list) or len(geometry["strips"]) != 8
            or any(row is not None and (not isinstance(row, dict) or row.keys() != STRIP)
                   for row in geometry["strips"])):
        raise ValueError("Invalid Light-only geometry; cooling metadata is not supported.")


def decode(data):
    inflater = zlib.decompressobj()
    raw = inflater.decompress(data, RAW_MAX + 1)
    if len(raw) > RAW_MAX or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
        raise ValueError("Invalid compressed metadata")
    doc = parse_json(raw.decode("utf-8"), exact=True)
    if (not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != 1
            or not isinstance(doc.get("settings"), dict)):
        raise ValueError("Unsupported portable metadata")
    _validate_scope(doc)
    return doc


def encode(doc):
    _validate_scope(doc)
    raw = _json(doc).encode("utf-8")
    if len(raw) > RAW_MAX:
        raise ValueError("Layout exceeds the ESP raw size limit.")
    data = zlib.compress(raw, 6)
    if len(data) > CAPACITY or not zlib.crc32(data):
        raise ValueError("Layout exceeds the ESP compressed capacity or has an invalid checksum.")
    return data


def revision(data):
    return hashlib.sha256(data).hexdigest()


def _names(value, limit):
    if (not isinstance(value, list) or len(value) != 8 or
            any(type(v) is not str or len(v) > limit or any(ord(c) < 32 for c in v) for v in value)):
        raise ValueError("Invalid layout names.")
    return value


def _project(entry, fields):
    if not isinstance(entry, dict):
        raise ValueError("Invalid layout entry.")
    return {k: v for k, v in entry.items() if k in fields}


def view(doc):
    _validate_scope(doc)
    v = doc["settings"]
    sizes = parse_json(v[SIZES])
    if (not isinstance(sizes, list) or len(sizes) != 8 or
            any(type(n) is not int or n not in FAN_SIZES_MM for n in sizes)):
        raise ValueError("Invalid physical fan sizes.")
    raw_xy = parse_json(v[XY], exact=True)
    if type(raw_xy["version"]) is not int:
        raise ValueError("Invalid case map version.")
    raw_xy["groups"] = [_project(g, GROUP) for g in raw_xy["groups"]]
    xy = load_xy(_json(raw_xy))
    raw_geometry = parse_json(v[GEOMETRY], exact=True)
    if doc.get("scope") == "light":
        # The renderer requires airflow; it stays local and is never serialized
        # into Light-owned metadata. The UI preserves its existing local value.
        for fan in raw_geometry["fans"]:
            fan["airflow"] = "in"
    geometry = parse_json(CaseGeometry.loads(_json(raw_geometry), sizes).dumps())
    # Do not infer or rewrite a stored ARGB mask from the fan channel mask.
    mask = v[ARGB_MASK]
    if type(mask) is not str or not re.fullmatch(r"[0-9]{1,3}", mask) or int(mask) > 255:
        raise ValueError("Invalid ARGB mask.")
    return dict(geometry=geometry, positions=xy["positions"], groups=xy["groups"], sizes=sizes,
                group_names=_names(parse_json(v[GROUP_NAMES]), 48),
                argb_mask=int(mask), argb_names=_names([v[k] for k in ARGB_NAMES], 32))


def _merge_rows(old, edits, allowed, *, fans=False):
    if not isinstance(edits, list) or len(edits) != 8:
        raise ValueError("Expected eight layout entries.")
    result = []
    for previous, edit in zip(old, edits):
        if not fans and allowed == STRIP and edit is None:
            if previous is not None and previous.keys() - allowed:
                raise ValueError("This strip contains fields Light cannot safely remove.")
            result.append(None)
            continue
        if not isinstance(edit, dict) or edit.keys() - allowed:
            raise ValueError("Unexpected layout entry fields.")
        if fans:
            if "airflow" in edit and edit["airflow"] != previous.get("airflow", "in"):
                raise ValueError("Fan airflow is read-only in Light.")
            edit = {k: v for k, v in edit.items() if k != "airflow"}
        if allowed == STRIP and "size" in edit:
            size = edit["size"]
            if not isinstance(size, list) or len(size) != 3 or size[1:] != [12, 5]:
                raise ValueError("ARGB bar cross-section must be 12 × 5 mm.")
        result.append({**(previous or {}), **edit})
    return result


def merge(doc, edits):
    """Modify only explicitly addressed fields, retaining hidden values verbatim."""
    v = doc["settings"]
    if "geometry" in edits:
        update = edits["geometry"]
        if not isinstance(update, dict) or not update or update.keys() - {"version", "dimensions", "fans", "strips"}:
            raise ValueError("Unexpected geometry fields.")
        if "version" in update and (type(update["version"]) is not int or update["version"] != 2):
            raise ValueError("Invalid geometry API version.")
        geometry = parse_json(v[GEOMETRY], exact=True)
        if "dimensions" in update:
            geometry["dimensions"] = update["dimensions"]
        if "fans" in update:
            geometry["fans"] = _merge_rows(geometry["fans"], update["fans"], FAN, fans=True)
        if "strips" in update:
            if geometry["version"] == 1 and "strips" in geometry:
                raise ValueError("Legacy geometry has hidden strip data; cannot safely migrate it.")
            geometry["strips"] = _merge_rows(geometry.get("strips", [None] * 8), update["strips"], STRIP)
            geometry["version"] = 2
        v[GEOMETRY] = _json(geometry)
    if "positions" in edits or "groups" in edits:
        xy = parse_json(v[XY], exact=True)
        if "positions" in edits:
            xy.update(version=2, positions=edits["positions"])
        if "groups" in edits:
            xy["groups"] = _merge_rows(xy["groups"], edits["groups"], GROUP)
        v[XY] = _json(xy)
    for name, key in (("sizes", SIZES), ("group_names", GROUP_NAMES)):
        if name in edits:
            v[key] = _json(edits[name])
    if "argb_mask" in edits:
        if type(edits["argb_mask"]) is not int:
            raise ValueError("Invalid ARGB mask.")
        v[ARGB_MASK] = str(edits["argb_mask"])
    if "argb_names" in edits:
        v.update(zip(ARGB_NAMES, _names(edits["argb_names"], 32)))
    view(doc)  # Validate the resulting layout, never canonicalize the full snapshot.


def read_snapshot(wire):
    reply = wire._record("META?", "META STATE ")
    state = re.fullmatch(r"META STATE ([0-9]{1,4}) ([0-9]{1,10})", reply)
    if state is None:
        raise OSError("Malformed metadata state reply.")
    size, checksum = map(int, state.groups())
    if size > CAPACITY or checksum > 0xffffffff or bool(size) != bool(checksum):
        raise OSError("Invalid metadata state reply.")
    data = bytearray()
    for offset in range(0, size, CHUNK):
        length = min(CHUNK, size - offset)
        reply = wire._record(f"META READ {checksum} {offset}", "META DATA ")
        part = re.fullmatch(rf"META DATA {checksum} {offset} ([0-9a-fA-F]{{{2 * length}}})", reply)
        if part is None:
            raise OSError("Unexpected metadata chunk reply.")
        data.extend(bytes.fromhex(part[1]))
    if zlib.crc32(data) != checksum:
        raise OSError("Metadata readback checksum mismatch.")
    return bytes(data)


def write_snapshot(wire, base, data):
    checksum = zlib.crc32(data)
    wire._write(f"META BEGIN {zlib.crc32(base)} {len(data)} {checksum}")
    wire._expect(f"META ACK {checksum} 0", "metadata begin")
    for offset in range(0, len(data), CHUNK):
        part = data[offset:offset + CHUNK]
        wire._write(f"META CHUNK {checksum} {offset} {part.hex()}")
        wire._expect(f"META ACK {checksum} {offset + len(part)}", "metadata chunk")
    wire._write(f"META COMMIT {checksum}")
    wire._expect(f"OK META_SAVED {checksum}", "metadata commit")
