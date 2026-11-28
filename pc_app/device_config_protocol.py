"""Typed commands and safe parsing for configuring ESP32 through USB.

Secrets are sent as UTF-8 hexadecimal because the legacy serial parser is
whitespace-delimited; they are never stored in QSettings or logged. The USB
port is a trusted local provisioning link, NOT an encrypted connection.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_HEX = re.compile(r"^(?:[0-9A-Fa-f]{2})+$")
_BROKER = re.compile(r"^[A-Za-z0-9._:-]+$")
# QSpinBox uses a signed int. Actual frequency limits come from the ESP32.
FAN_PWM_INT_MAX = (1 << 31) - 1


@dataclass(frozen=True)
class FanPwmConfig:
    hz: int
    default_hz: int
    min_hz: int
    max_hz: int


def fan_pwm_command(hz: int, *, min_hz: int = 1,
                    max_hz: int = FAN_PWM_INT_MAX) -> str:
    """One shared supply frequency, persisted by ESP32 on explicit apply."""
    if (type(min_hz) is not int or type(max_hz) is not int or
            not 1 <= min_hz <= max_hz <= FAN_PWM_INT_MAX):
        raise ValueError("Некоректний діапазон частоти PWM від ESP32")
    if type(hz) is not int or not min_hz <= hz <= max_hz:
        raise ValueError(f"Частота PWM має бути цілим числом від {min_hz} до {max_hz} Гц")
    return f"FANPWM {hz}"


def parse_fan_pwm_config(line: str) -> FanPwmConfig:
    parts = line.split()
    if len(parts) != 5 or parts[0] != "FANPWM":
        raise ValueError("Некоректна відповідь частоти PWM від ESP32")
    values: dict[str, int] = {}
    for part in parts[1:]:
        match = re.fullmatch(r"(HZ|MIN|MAX|DEFAULT)=([0-9]+)", part)
        if match is None or match[1] in values:
            raise ValueError("Некоректні параметри частоти PWM від ESP32")
        values[match[1]] = int(match[2])
    if values.keys() != {"HZ", "MIN", "MAX", "DEFAULT"}:
        raise ValueError("Некоректні параметри частоти PWM від ESP32")
    for field in ("HZ", "DEFAULT"):
        fan_pwm_command(values[field], min_hz=values["MIN"], max_hz=values["MAX"])
    return FanPwmConfig(values["HZ"], values["DEFAULT"], values["MIN"], values["MAX"])


def encode_value(value: str, max_bytes: int, *, empty: bool = False) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Некоректний текст налаштування")
    data = value.encode("utf-8")
    if len(data) > max_bytes or (not data and not empty):
        raise ValueError(f"Значення має містити 1–{max_bytes} байтів UTF-8")
    return data.hex().upper() if data else "-"


def decode_value(hex_text: str, max_bytes: int) -> str:
    if hex_text == "-":
        return ""
    if (not isinstance(hex_text, str) or len(hex_text) > max_bytes * 2 or
            not _HEX.fullmatch(hex_text)):
        raise ValueError("Некоректна HEX-відповідь від ESP")
    raw = bytes.fromhex(hex_text)
    if b"\x00" in raw:
        raise ValueError("Нульовий байт у відповіді ESP")
    return raw.decode("utf-8")


def fields(line: str, prefix: str) -> dict[str, str]:
    if not line.startswith(prefix + " "):
        raise ValueError("Неправильна відповідь ESP")
    params = {}
    for item in line[len(prefix) + 1:].split():
        if "=" in item:
            key, value = item.split("=", 1)
            params[key] = value
    return params


def wifi_command(ssid: str, password: str, *, previous_ssid: str = "",
                 configured: bool = False, open_network: bool = False) -> str:
    identifier = encode_value(ssid, 32)
    if open_network:
        token = "-"
    elif password:
        raw = password.encode("utf-8")
        if not 8 <= len(raw) <= 64:
            raise ValueError("WPA2 пароль має містити 8–64 байти UTF-8")
        token = encode_value(password, 64)
    elif configured and ssid == previous_ssid:
        token = "KEEP"
    else:
        raise ValueError("Введи пароль нової Wi-Fi мережі або вибери відкриту мережу")
    return f"WIFI SETHEX {identifier} {token}"


def mqtt_commands(*, host: str, port: int, username: str, password: str,
                  enabled: bool, discovery: bool,
                  current: dict[str, object] | None = None,
                  allow_temperatures: bool | None = None) -> list[str]:
    previous = current or {}
    broker = host.strip()
    if broker and (len(broker) > 63 or not _BROKER.fullmatch(broker)):
        raise ValueError("MQTT broker: потрібна IP-адреса або hostname без пробілів")
    if enabled and not broker:
        raise ValueError("Введи MQTT broker перед увімкненням")
    if not 1 <= port <= 65535:
        raise ValueError("MQTT порт повинен бути 1–65535")
    if not username and password:
        raise ValueError("Вкажи MQTT користувача, перш ніж вводити пароль")
    if len(username.encode("utf-8")) >= 32:
        raise ValueError("MQTT ім’я користувача завелике (макс. 31 байт)")
    if len(password.encode("utf-8")) >= 64:
        raise ValueError("MQTT пароль завеликий (макс. 63 байти)")
    commands = []
    if broker and (broker != previous.get("host") or port != previous.get("port")):
        commands.append(f"MQTT BROKER {broker} {port}")
    old_user = str(previous.get("username", ""))
    if username:
        if password:
            commands.append(
                f"MQTT AUTHHEX {encode_value(username, 31)} {encode_value(password, 63)}"
            )
        elif username != old_user:
            raise ValueError("Для нового MQTT користувача потрібно вказати пароль")
    elif old_user:
        commands.append("MQTT AUTH CLEAR")
    if discovery != previous.get("discovery"):
        commands.append(f"MQTT HA {'ON' if discovery else 'OFF'}")
    if (allow_temperatures is not None and
            allow_temperatures != previous.get("allow_temperatures")):
        commands.append(f"MQTT TEMP {'ON' if allow_temperatures else 'OFF'}")
    if enabled != previous.get("enabled"):
        commands.append(f"MQTT {'ON' if enabled else 'OFF'}")
    return commands

def mqtt_transaction_commands(*, host: str, port: int, username: str, password: str,
                              enabled: bool, discovery: bool, allow_temperatures: bool,
                              current: dict[str, object] | None = None) -> list[str]:
    """Build a v7 serial transaction. No intermediate command writes ESP NVS."""
    legacy = mqtt_commands(
        host=host, port=port, username=username, password=password,
        enabled=enabled, discovery=discovery,
        allow_temperatures=allow_temperatures, current=current,
    )
    if not legacy:
        return []
    ops = ["MQTT TX START"]
    for command in legacy:
        if command.startswith("MQTT BROKER "):
            ops.append(command.replace("MQTT BROKER ", "MQTT TX BROKER ", 1))
        elif command.startswith("MQTT AUTHHEX "):
            ops.append(command.replace("MQTT AUTHHEX ", "MQTT TX AUTHHEX ", 1))
        elif command == "MQTT AUTH CLEAR":
            ops.append("MQTT TX AUTHHEX - -")
    ops.append(f"MQTT TX FLAGS {int(enabled)} {int(discovery)} {int(allow_temperatures)}")
    ops.append("MQTT TX COMMIT")
    return ops
