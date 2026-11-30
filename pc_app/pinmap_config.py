"""Safety validation for the ESP32-S3 PWM/TACH/ARGB GPIO mapping."""
from __future__ import annotations

TYPES = ("PWM", "TACH", "ARGB")
DEFAULTS = {
    "PWM": (21, 35, 39, 42, 6, 16, 10, 14),
    "TACH": (47, 36, 40, 2, 5, 15, 9, 13),
    "ARGB": (48, 37, 41, 1, 4, 7, 46, 12),
}
# Standard native-USB N16R8 image uses these pins for FAN2/ARGB2 instead of
# GPIO35/36/37, which are permanently occupied by Octal PSRAM.
N16R8_DEFAULTS = {
    kind: tuple(11 if kind == "PWM" and i == 1 else
                8 if kind == "TACH" and i == 1 else
                17 if kind == "ARGB" and i == 1 else pin
                for i, pin in enumerate(values))
    for kind, values in DEFAULTS.items()
}


# Separate physical prototype; the existing PCB maps are unchanged.
PROTOTYPE_DEFAULTS = {
    "PWM": (21, 17, 39, 42, 6, 16, 10, 14),
    "TACH": (47, 11, 40, 2, 5, 15, 9, 13),
    "ARGB": (48, 18, 41, 1, 4, 7, 8, 12),
}


def allowed_for_slot(pin: int, kind: str, channel: int, *, prototype: bool = False, roles: bool = False, uart_free: bool = False) -> bool:
    if kind not in TYPES or not 1 <= channel <= 8 or type(pin) is not int:
        return False
    if pin == 0 and roles:
        return True
    if (not 0 <= pin <= 48 or pin in (0, 3, 19, 20, 45) or
            (pin in (43, 44) and not uart_free) or 22 <= pin <= 32):
        return False
    if 33 <= pin <= 37 or pin == 46:
        return not prototype and pin == DEFAULTS[kind][channel - 1]
    return True


def allowed_pc_pin(pin: int, legacy: int = 0, *, uart_free: bool = False,
                   sense: bool = False) -> bool:
    if type(pin) is not int:
        return False
    if pin in (43, 44):
        return uart_free and (pin == 44 or sense)
    return (pin == 0 or pin == legacy or
            (1 <= pin <= 18 and pin != 3) or pin == 21 or
            38 <= pin <= 42 or pin in (47, 48))


def validate_map(pins: dict[str, tuple[int, ...] | list[int]], *, prototype: bool = False,
                 roles: bool = False, pc_defaults=(0, 0), uart_free: bool = False) -> None:
    expected = set(TYPES) | ({"PC"} if roles else set())
    if set(pins) != expected:
        raise ValueError("Потрібна повна карта GPIO")
    used: set[int] = set()
    if roles:
        if len(pins["PC"]) != 2:
            raise ValueError("Потрібні два призначення PC Power")
        power, sense = pins["PC"]
        if bool(power) != bool(sense):
            raise ValueError("PWR_SW та PLED потрібно призначити або вимкнути разом")
        for i, (pin, default) in enumerate(zip(pins["PC"], pc_defaults)):
            if not allowed_pc_pin(pin, default, uart_free=uart_free, sense=i == 1):
                raise ValueError(f"PC Power: GPIO{pin} зарезервований")
            if pin and pin in used:
                raise ValueError(f"GPIO{pin} має два призначення")
            if pin:
                used.add(pin)
    for kind in TYPES:
        values = pins[kind]
        if len(values) != 8:
            raise ValueError(f"{kind}: потрібно 8 GPIO")
        for channel, pin in enumerate(values, 1):
            if not allowed_for_slot(pin, kind, channel, prototype=prototype, roles=roles, uart_free=uart_free):
                raise ValueError(f"{kind} {channel}: GPIO{pin} недоступний або зарезервований")
            if pin == 0:
                continue
            if pin in used:
                raise ValueError(f"GPIO{pin} призначений кільком функціям")
            used.add(pin)
    if roles:
        for ch, (pwm, tach) in enumerate(zip(pins["PWM"], pins["TACH"]), 1):
            if bool(pwm) != bool(tach):
                raise ValueError(f"FAN {ch}: PWM та TACH потрібно вимкнути разом")


def default_map(*, n16r8: bool = False, prototype: bool = False, prototype_revision: int = 2) -> dict[str, list[int]]:
    defaults = PROTOTYPE_DEFAULTS if prototype else N16R8_DEFAULTS if n16r8 else DEFAULTS
    result = {key: list(values) for key, values in defaults.items()}
    if prototype and prototype_revision == 1:
        # Older prototype firmware reported N16R8_PROTOTYPE without PROTO_REV.
        result['PWM'][1], result['ARGB'][1] = 18, 17
    return result
