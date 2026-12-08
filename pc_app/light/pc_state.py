"""Explicit PWR_LED polarity and feedback-derived PC state on C6 firmware."""

from .transport import RequestError, _wire_fields

POLARITIES = {"none", "high", "low"}
STATES = {"unknown", "on", "off"}


def validate_polarity(polarity):
    if type(polarity) is not str or polarity not in POLARITIES:
        raise RequestError("Choose none, high or low for the PC power indicator polarity.")


def force_duration(caps):
    # Old PC_PULSE firmware uses a two-second press; new force-off firmware
    # advertises its bounded five-second hold explicitly.
    value = caps.get("PC_FORCE_MS", "2000")
    if value not in {"2000", "5000"}:
        raise RequestError("Unsupported PC force-off duration.", 409)
    return int(value)


def read_state(wire):
    try:
        fields = _wire_fields(wire._record("PCSTATE?", "PCSTATE "))
        if fields.keys() != {"POLARITY", "STATE", "PWR_LED_LEVEL"}:
            raise ValueError
        polarity, state, raw_level = (fields[key] for key in ("POLARITY", "STATE", "PWR_LED_LEVEL"))
        if polarity not in POLARITIES or state not in STATES or raw_level not in {"NA", "0", "1"}:
            raise ValueError
        level = None if raw_level == "NA" else int(raw_level)
        if state != "unknown":
            if polarity == "none" or level is None:
                raise ValueError
            expected = "on" if level == int(polarity == "high") else "off"
            if state != expected:
                raise ValueError
        return {"polarity": polarity, "state": state, "level": level}
    except (KeyError, ValueError) as exc:
        raise OSError("Invalid PC power state readback.") from exc


def set_polarity(wire, polarity):
    validate_polarity(polarity)
    before = read_state(wire)
    if before["polarity"] == polarity:
        return before
    wire._write(f"PCSTATE POLARITY {polarity}")
    wire._expect("OK PCSTATE_SAVED", "PC power indicator polarity")
    after = read_state(wire)
    if after["polarity"] != polarity:
        raise RequestError("Controller did not confirm the PC power indicator polarity; read it again.", 409)
    return after
