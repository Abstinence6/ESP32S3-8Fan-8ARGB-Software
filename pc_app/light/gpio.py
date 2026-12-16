"""ESP32-C6 PINCFG and scoped strip-count setup over the owned USB transport."""
import re

from . import firmware_update as firmware
from .transport import CHANNELS, RequestError, _wire_fields


STATES = {"EMPTY", "VALID", "INVALID", "UNAVAILABLE"}
# GPIO14 is physically available on Waveshare C6 Zero; generic firmware
# continues to omit it. Writes always use the device's reported allowlist.
SAFE_PINS = {0, 1, 2, 3, 14, 18, 19, 20, 21, 22, 23}
PC_ROLE_COUNT = 2  # PWR_SW, PWR_LED


def validate(action, body):
    if action == "read":
        return
    if body["confirm"] is not True or not isinstance(body["revision"], str):
        raise RequestError("Confirm the wiring and supply the current GPIO revision.")
    if action == "reboot":
        return
    if action == "map":
        pins = body["pins"]
        if (not isinstance(pins, list) or len(pins) not in (len(CHANNELS), len(CHANNELS) + PC_ROLE_COUNT, len(CHANNELS) + PC_ROLE_COUNT + 1)
                or any(type(pin) is not int for pin in pins)):
            raise RequestError("Supply eight integer ARGB GPIOs, optionally followed by PWR_SW, PWR_LED and STATUS_LED GPIOs.")
        return
    if type(body["channel"]) is not int or body["channel"] not in CHANNELS:
        raise RequestError("Channel must be an integer from 1 to 8.")
    if action == "save" and type(body["pin"]) is not int:
        raise RequestError("GPIO must be an integer.")
    if action == "count" and (type(body["count"]) is not int or not 1 <= body["count"] <= 170):
        raise RequestError("LED count must be an integer from 1 to 170.")


def identity(caps):
    mac, usb = caps.get("USB_MAC", ""), caps.get("USB")
    if usb in firmware.VARIANTS and firmware.MAC.fullmatch(mac) and mac not in ("0" * 12, "f" * 12):
        return usb, mac
    return None


def read_pins(wire, pc_roles=False, status_role=False):
    line = wire._record("PINCFG ALL?" if status_role else "PINCFG FULL?" if pc_roles else "PINCFG?", "PINCFG ")

    def pins(field):
        if not re.fullmatch(r"(?:-1|0|[1-9][0-9]?)(?:,(?:-1|0|[1-9][0-9]?))*", field):
            raise ValueError
        return [int(value) for value in field.split(",")]

    try:
        fields = _wire_fields(line)
        state, pending = fields["STATE"], fields["PENDING"]
        allowed, configured, effective = (pins(fields[key]) for key in ("ALLOWED", "CONFIGURED", "EFFECTIVE"))
        result: dict[str, str | bool | list[int] | int | None] = dict(
            state=state, pending=pending == "1", allowed=allowed, configured=configured, effective=effective)
        if len(configured) != len(CHANNELS) or len(effective) != len(CHANNELS):
            raise ValueError
        if pc_roles:
            pc_configured, pc_effective = (pins(fields[key]) for key in ("PC_CONFIGURED", "PC_EFFECTIVE"))
            level = fields["PWR_LED_LEVEL"]
            if (len(pc_configured) != PC_ROLE_COUNT or len(pc_effective) != PC_ROLE_COUNT
                    or level not in ({"NA"} if pc_effective[1] == -1 else {"NA", "0", "1"})):
                raise ValueError
            result.update(pc_configured=pc_configured, pc_effective=pc_effective,
                          pwr_led_level=None if level == "NA" else int(level))
            configured, effective = configured + pc_configured, effective + pc_effective
        if status_role:
            if not pc_roles:
                raise ValueError
            status_allowed = pins(fields["STATUS_ALLOWED"])
            status_configured, status_effective = (pins(fields[key]) for key in ("STATUS_CONFIGURED", "STATUS_EFFECTIVE"))
            if (len(status_configured) != 1 or len(status_effective) != 1
                    or len(set(status_allowed)) != len(status_allowed)
                    or not set(status_allowed) <= (SAFE_PINS | {8})
                    or any(pin != -1 and pin not in status_allowed for pin in status_configured + status_effective)):
                raise ValueError
            result.update(status_allowed=status_allowed, status_configured=status_configured, status_effective=status_effective)
        if (state not in STATES or pending not in {"0", "1"}
                or len(set(allowed)) != len(allowed) or not set(allowed) <= SAFE_PINS
                or (pending == "1") != (state == "VALID" and assignment(result, "configured") != assignment(result, "effective"))
                or (state != "VALID" and (any(pin != -1 for pin in configured) or effective != configured))):
            raise ValueError
        for key, mapping in (("configured", configured), ("effective", effective)):
            assigned = [pin for pin in mapping if pin != -1]
            if len(set(assigned)) != len(assigned) or not set(assigned) <= set(allowed):
                raise ValueError
            if status_role:
                status_pin = result["status_" + key][0]
                if status_pin in assigned or (state != "VALID" and status_pin != -1):
                    raise ValueError
    except (KeyError, ValueError) as exc:
        raise OSError("Invalid GPIO configuration readback.") from exc
    return result


def assignment(readback, key):
    return readback[key] + readback.get("pc_" + key, []) + readback.get("status_" + key, [])


def configuration(readback):
    # Sense can change between reads; it is not part of the configuration revision.
    return {key: value for key, value in readback.items() if key != "pwr_led_level"}


def save_pin(wire, current, channel, pin):
    pins = current["configured"].copy()
    pins[channel - 1] = pin
    return save_map(wire, current, pins)


def save_map(wire, current, pins):
    if current["state"] == "UNAVAILABLE" or current["pending"]:
        raise RequestError("GPIO configuration is not currently writable.", 409)
    pc_roles = "pc_configured" in current
    status_role = "status_configured" in current
    if len(pins) == len(CHANNELS):
        pins = pins + current.get("pc_configured", [])
    if status_role and len(pins) == len(CHANNELS) + PC_ROLE_COUNT:
        pins = pins + current["status_configured"]
    if len(pins) != len(assignment(current, "configured")):
        raise RequestError("Firmware does not advertise the requested GPIO roles.", 409)
    if pins == assignment(current, "configured"):
        raise RequestError("Choose a different GPIO assignment.", 409)
    assigned = [pin for pin in pins if pin != -1]
    if (len(assigned) != len(set(assigned)) or
            any(pin != -1 and pin not in (current["status_allowed"] if status_role and i == len(pins)-1 else current["allowed"])
                for i, pin in enumerate(pins))):
        raise RequestError("Choose an unused GPIO allowed by the controller.", 409)
    active = assignment(current, "effective")
    if any(pin != -1 and pin == live_pin and i != j and max(i, j) >= len(CHANNELS)
           for i, pin in enumerate(pins) for j, live_pin in enumerate(active)):
        raise RequestError("Release the GPIO and reboot before assigning it to another role.", 409)
    wire._write(("PINCFG SETALL " if status_role else "PINCFG SETROLES " if pc_roles else "PINCFG SET ") + " ".join(map(str, pins)))
    wire._expect("OK PINCFG_SAVED", "GPIO save")
    confirmed = read_pins(wire, pc_roles, status_role)
    expected = {**configuration(current), "state": "VALID", "pending": True, "configured": pins[:len(CHANNELS)]}
    if pc_roles:
        expected["pc_configured"] = pins[len(CHANNELS):len(CHANNELS)+PC_ROLE_COUNT]
    if status_role:
        expected["status_configured"] = pins[-1:]
    if configuration(confirmed) != expected:
        raise RequestError("Controller did not confirm the saved GPIO map; read it again.", 409)
    return confirmed


def save_count(wire, current, channel, count):
    index = channel - 1
    if current["pending"] or current["effective"][index] == -1:
        raise RequestError("Apply a GPIO assignment before setting its LED count.", 409)
    counts = wire._led_counts()
    if counts[index] != count:
        counts[index] = count
        wire._write(f"STRIP {channel} {count}")
        wire._expect("OK STRIP_SAVED", "LED count save")
        if wire._led_counts() != counts:
            raise RequestError("Controller did not confirm the LED count; read it again.", 409)
    return counts