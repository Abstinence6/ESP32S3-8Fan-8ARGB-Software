"""Strict, USB-only lighting actions. No raw command or cooling verbs."""
from __future__ import annotations

from ipaddress import IPv4Address
import re

from ..case_layout import FIRST_SPATIAL, FIRST_SPATIAL_3D, MAX_LAYOUT, group_command, validate_geometry, validate_group
from ..native_effects_protocol import MODES, make_fx_set
from .transport import RequestError, _wire_fields
from . import spatial3d

FX = {"mode", "primary", "secondary", "speed", "brightness", "direction"}
STRIP = {"count", "reverse", "brightness", "led_counts"}
FIELDS = {
    "effect": {"channel", *FX}, "effects": {"channel"},
    "group_get": {"slot"}, "group_set": {"slot", "group", "positions"},
    "group_start": {"slot"}, "group_stop": {"slot"}, "group_save": {"slot", "boot"},
    "identify": {"channel"}, "calibration": {"channel", "enabled"},
    "channel_get": {"channel"}, "channel_set": {"channel", *STRIP}, "network": set(),
}


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Expected an integer between {low} and {high}.")
    return value


def _wire_int(value, low, high):
    if not re.fullmatch(r"[0-9]{1,5}", value):
        raise ValueError("Invalid integer in lighting readback.")
    return _int(int(value), low, high)


def _rgb(value):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError("Expected a three-byte RGB array.")
    return [_int(n, 0, 255) for n in value]


def _positions(positions, *, physical=False):
    if not isinstance(positions, list) or len(positions) != 8 or any(
            not isinstance(p, list) or len(p) != 3 for p in positions):
        raise ValueError("Expected eight [x,y,angle] positions.")
    xy = validate_geometry([p[:2] for p in positions], physical=physical)
    return [p + [_int(entry[2], 0, 359)] for p, entry in zip(xy, positions)]


def _fan_counts(value):
    if type(value) is not dict or value.keys() != {"ring", "hub"}:
        raise ValueError("Expected exactly the fan ring and hub LED counts.")
    ring, hub = (_int(value[key], 0, 170) for key in ("ring", "hub"))
    _int(ring + hub, 1, 170)
    return {"ring": ring, "hub": hub}


def validate(action, values):
    if type(action) is not str or action not in FIELDS or not isinstance(values, dict):
        raise RequestError("Unexpected lighting action or fields.")
    fields = values.keys()
    if action == "channel_set":
        if not {"channel"} < fields <= FIELDS[action]:
            raise RequestError("Supply a channel and at least one strip setting.")
    elif fields != FIELDS[action]:
        raise RequestError("Unexpected lighting action or fields.")
    try:
        if "channel" in values and not (action in ("effects", "effect") and values["channel"] == "all"):
            _int(values["channel"], 1, 8)
        if "slot" in values:
            _int(values["slot"], 1, 8)
        for flag in ("enabled", "boot", "reverse"):
            if flag in values and type(values[flag]) is not bool:
                raise ValueError(f"Expected a boolean {flag}.")
        if action == "effect":
            make_fx_set(**{**values, "channel": 1})
            _rgb(values["primary"])
            _rgb(values["secondary"])
        elif action == "group_set":
            group = validate_group(values["group"])
            if not group["channels"]:
                raise ValueError("Choose one or more group channels.")
            _positions(values["positions"], physical=group['layout'] >= FIRST_SPATIAL_3D)
        elif action == "channel_set":
            if "count" in values:
                _int(values["count"], 1, 170)
            if "brightness" in values:
                _int(values["brightness"], 0, 255)
            if "led_counts" in values:
                counts = _fan_counts(values["led_counts"])
                if "count" in values and sum(counts.values()) != values["count"]:
                    raise ValueError("Fan ring and hub counts must add up to the channel LED count.")
    except ValueError as exc:
        raise RequestError(str(exc)) from exc


def _read_fields(wire, command, prefix, target=None):
    line = wire._record(command, prefix + " ")
    try:
        fields = _wire_fields(line)
        if target and fields.get(target[0]) != str(target[1]):
            raise ValueError("Wrong lighting target.")
        return fields
    except ValueError as exc:
        raise OSError(f"Invalid {prefix} readback.") from exc


def _colors(fields, key):
    return _rgb([_wire_int(n, 0, 255) for n in fields[key].split(",")])


def _effect(wire, channel):
    f = _read_fields(wire, f"FX? {channel}", "FX", ("CH", channel))
    try:
        row = dict(channel=channel, mode=_wire_int(f["MODE"], 1, len(MODES)),
                   primary=_colors(f, "R1"), secondary=_colors(f, "R2"),
                   speed=_wire_int(f["SPEED"], 1, 10), brightness=_wire_int(f["BRIGHT"], 0, 255),
                   direction=_wire_int(f["DIR"], 0, 1), boot=bool(_wire_int(f["BOOT"], 0, 1)),
                   active=bool(_wire_int(f["ACTIVE"], 0, 1)))
        if row["active"] and _wire_int(f["GROUP"], 0, 8):
            raise ValueError("A group owns the active effect.")
        return row
    except (KeyError, ValueError) as exc:
        raise OSError("Invalid FX readback.") from exc


def _mask(channels):
    return sum(1 << (ch - 1) for ch in channels)


def _group(wire, slot):
    f = _read_fields(wire, f"FXGROUP? {slot}", "FXGROUP", ("ID", slot))
    try:
        angles = [_wire_int(n, 0, 359) for n in f["ANGLES"].split(",")]
        group = validate_group(dict(fade=0, channels=[_wire_int(n, 1, 8) for n in f["CHANNELS"].split(",")]
                                   if f["CHANNELS"] else [],
                                   boot=bool(_wire_int(f["BOOT"], 0, 1)), layout=_wire_int(f["LAYOUT"], 0, MAX_LAYOUT),
                                   gap=_wire_int(f["GAP"], 0, 64), reverse=_wire_int(f["REVERSE"], 0, 255),
                                   mode=_wire_int(f["MODE"], 1, len(MODES)), speed=_wire_int(f["SPEED"], 1, 10),
                                   bright=_wire_int(f["BRIGHT"], 0, 255), direction=_wire_int(f["DIR"], 0, 1),
                                   primary=_colors(f, "R1"), secondary=_colors(f, "R2")))
        group.pop("fade")  # The console does not report this transient setting.
        active = _wire_int(f["ACTIVE"], 0, 255)
        if len(angles) != 8 or active & ~_mask(group["channels"]):
            raise ValueError("Invalid group membership or angles.")
        coords = [[None, None]] * 8
        if group["layout"] >= FIRST_SPATIAL:
            physical = group['layout'] >= FIRST_SPATIAL_3D
            xy = [_wire_int(n, 0 if physical else 40, 515) for n in f["XY"].split(",")]
            coords = validate_geometry([xy[i:i + 2] for i in range(0, len(xy), 2)], physical=physical)
        result = dict(slot=slot, group=group, active_mask=active,
                      positions=[[x, y, angle] for (x, y), angle in zip(coords, angles)])
        if group['layout'] >= FIRST_SPATIAL_3D:
            result['spatial3d'] = spatial3d.read(wire)
        return result
    except (KeyError, ValueError) as exc:
        raise OSError("Invalid FXGROUP readback.") from exc


def _fan_geometry(wire, channel, count):
    f = _read_fields(wire, f"FANLED? {channel}", "FANLED", ("CH", channel))
    try:
        if f.keys() != {"CH", "RING", "HUB", "LEDS"}:
            raise ValueError("Unexpected fan geometry fields.")
        counts = _fan_counts({key.lower(): _wire_int(f[key], 0, 170) for key in ("RING", "HUB")})
        if sum(counts.values()) != _wire_int(f["LEDS"], 1, 170) or sum(counts.values()) != count:
            raise ValueError("Fan geometry does not match channel length.")
        return counts
    except (KeyError, ValueError) as exc:
        raise OSError("Invalid fan geometry readback.") from exc


def _strip(wire, channel, *, fan_geometry=False):
    f = _read_fields(wire, f"STRIPCFG? {channel}", "STRIPCFG", ("CH", channel))
    status = _read_fields(wire, "ARGBSTATUS", "ARGBSTATUS")
    try:
        row = dict(channel=channel, count=_wire_int(f["LEDS"], 1, 170), reverse=bool(_wire_int(f["REVERSE"], 0, 1)),
                   brightness=_wire_int(f["BRIGHT"], 0, 255), budget_ma=_wire_int(status["LIMIT_MA"], 100, 20000))
    except (KeyError, ValueError) as exc:
        raise OSError("Invalid channel configuration readback.") from exc
    if fan_geometry:
        row["led_counts"] = _fan_geometry(wire, channel, row["count"])
    return row


def _network(wire):
    f = _read_fields(wire, "WIFI CONFIG?", "WIFI_CONFIG")
    try:
        enabled = bool(_wire_int(f["ENABLED"], 0, 1))
        connected = bool(_wire_int(f["CONNECTED"], 0, 1))
        ip = None if f["IP"] == "-" else str(IPv4Address(f["IP"]))
        if connected != (ip is not None) or (connected and not enabled):
            raise ValueError("Inconsistent network state.")
        return dict(enabled=enabled, connected=connected, ip=ip)
    except (KeyError, ValueError) as exc:
        raise OSError("Invalid network readback.") from exc


def _send(wire, command, ack):
    wire._write(command)
    wire._expect(ack, command.split()[0])


def _confirm(actual, expected):
    if any(actual[k] != v for k, v in expected.items()):
        raise RequestError("Controller did not confirm the requested lighting change.", 409)
    return actual


def _need(caps, key):
    if caps.get(key) != "1":
        raise RequestError(f"Firmware does not advertise {key}.", 409)


def _cap(caps, key, actual, high):
    try:
        maximum = _wire_int(caps[key], 0, 255)
    except (KeyError, ValueError) as exc:
        raise RequestError(f"Firmware did not provide a safe {key} limit.", 409) from exc
    if actual > min(maximum, high):
        raise RequestError(f"Firmware does not support that {key} value.", 409)


def _available(wire):
    return [row["channel"] for row in wire._read_zones() if row["available"]]


def _targets(wire, channel):
    available = _available(wire)
    if not available or (channel != "all" and channel not in available):
        raise RequestError("Requested ARGB channels are unavailable.", 409)
    return available if channel == "all" else [channel]


def _groups(wire, caps, action, values):
    _need(caps, "FXGROUP")
    slot = values["slot"]
    before = _group(wire, slot)
    if action == "group_get":
        return before
    wanted = {**before, "group": before["group"].copy()}
    channels = before["group"]["channels"]
    op = action.removeprefix("group_").upper()
    command = f"FXGROUP {op} {slot}"
    if action == "group_set":
        group, positions = values["group"], values["positions"]
        _cap(caps, "FXMAX", group["mode"], len(MODES))
        _cap(caps, "FXLAYOUT", group["layout"], MAX_LAYOUT)
        if group["boot"] != before["group"]["boot"]:
            raise RequestError("Use group_save for changing boot settings.", 409)
        available = _available(wire)
        channels = group["channels"]
        if not set(channels).issubset(available):
            raise RequestError("A group channel is unavailable.", 409)
        if group['layout'] >= FIRST_SPATIAL_3D:
            wanted['spatial3d'] = spatial3d.require_members(wire, channels)
        else:
            wanted.pop('spatial3d', None)
        command = group_command(slot, group, positions, _mask(available))
        wanted.update(group={k: v for k, v in group.items() if k != "fade"},
                      active_mask=_mask(channels), positions=positions if group["layout"] >= FIRST_SPATIAL
                      else [[None, None, p[2]] for p in positions])
    elif action == "group_start":
        if not channels or not set(channels).issubset(_available(wire)):
            raise RequestError("Set the group and connect its channels before starting it.", 409)
        wanted["active_mask"] = _mask(channels)
        if before['group']['layout'] >= FIRST_SPATIAL_3D:
            wanted['spatial3d'] = spatial3d.require_members(wire, channels)
    elif action == "group_stop":
        wanted["active_mask"] = 0
    else:
        if not channels:
            raise RequestError("Set the group before saving it.", 409)
        command += f" {int(values['boot'])}"
        wanted["group"]["boot"] = values["boot"]
    _send(wire, command, "OK FXGROUP")
    return _confirm(_group(wire, slot), wanted)


def run(wire, action, values):
    if action == "network":
        return _network(wire)
    if action.startswith("group_"):
        return _groups(wire, wire._version(), action, values)
    channel = values["channel"]
    if action in ("effects", "effect"):
        caps = wire._version()
        _need(caps, "FX")
        targets = _targets(wire, channel)
        if action == "effects":
            return {"effects": [_effect(wire, ch) for ch in targets]}
        _cap(caps, "FXMAX", values["mode"], len(MODES))
        params = {k: values[k] for k in FX}
        for ch in targets:
            _send(wire, make_fx_set(ch, **params), "OK FX")
        return {"effects": [_confirm(_effect(wire, ch), {**params, "active": True}) for ch in targets]}
    if action in ("identify", "calibration"):
        verb = "IDENTIFY" if action == "identify" else "LEDCAL"
        _need(wire._version(), verb)
        _targets(wire, channel)
        set_value = f" {int(values['enabled'])}" if action == "calibration" else ""
        marker = f" ON={int(values['enabled'])}" if action == "calibration" else ""
        _send(wire, f"{verb} {channel}{set_value}", f"OK {verb} CH={channel}{marker}")
        return {**values, "acknowledged": True}
    caps = wire._version()
    if "led_counts" in values:
        _need(caps, "FAN_GEOMETRY")
    fan_geometry = caps.get("FAN_GEOMETRY") == "1"
    _targets(wire, channel)
    before = _strip(wire, channel, fan_geometry=fan_geometry)
    if action == "channel_get":
        return before
    if "led_counts" in values and sum(values["led_counts"].values()) != values.get("count", before["count"]):
        raise RequestError("Fan ring and hub counts must add up to the current channel LED count.", 409)
    # Each setter reads the current budget inside the controller, so no stale
    # host copy can overwrite a budget changed by another transport.
    # Setters are sequential: a later failure leaves earlier writes applied.
    # Never retry automatically; the caller must reread after a failed save.
    for key, verb, ack in (("count", "STRIP", "OK STRIP_SAVED"), ("reverse", "REVERSE", "OK STRIP_SAVED"),
                           ("brightness", "BRIGHT", "OK")):
        if key in values and before[key] != values[key]:
            _send(wire, f"{verb} {channel} {int(values[key])}", ack)
    if "led_counts" in values:
        # Legacy length changes deliberately reset the partition to all rim LEDs.
        current_counts = ({"ring": values["count"], "hub": 0} if values.get("count", before["count"]) != before["count"]
                          else before["led_counts"])
        if current_counts != values["led_counts"]:
            counts = values["led_counts"]
            _send(wire, f"FANLED {channel} {counts['ring']} {counts['hub']}", "OK FANLED")
    return _confirm(_strip(wire, channel, fan_geometry=fan_geometry), values)
