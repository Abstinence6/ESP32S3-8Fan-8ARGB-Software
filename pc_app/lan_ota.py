"""Authenticated local-LAN OTA; never upload a merged image or send the key."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import json
from pathlib import Path
import re

try:
    from .firmware_update import _inspect_application_bytes
except ImportError:
    from firmware_update import _inspect_application_bytes

PORT = 8765
MAX_IMAGE = 4 * 1024 * 1024
TARGETS = ("FANARGB-OTA-V1:N16R8-R2-DC", "FANARGB-OTA-V1:N16R8-R2-LOCKED",
           "FANARGB-OTA-V1:N16R8-PROTO-DC", "FANARGB-OTA-V1:N16R8-PROTO-LOCKED",
           "FANARGB-OTA-V1:N16R8-PROTO2-DC", "FANARGB-OTA-V1:N16R8-PROTO2-LOCKED",
           "FANARGB-OTA-V1:N16R8-LC25-DC", "FANARGB-OTA-V1:N16R8-LC25-LOCKED")
HEX = re.compile(r"[0-9a-f]{64}\Z")


def address(value: str) -> str:
    ip = ipaddress.IPv4Address(value.strip())
    if not any(ip in ipaddress.IPv4Network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Потрібна локальна IPv4-адреса ESP32")
    return str(ip)


def key_bytes(value: str) -> bytes:
    if not HEX.fullmatch(value.lower()) or not int(value, 16):
        raise ValueError("Ключ OTA: 64 шістнадцяткові символи, не нульовий")
    return bytes.fromhex(value)


def signature(key: bytes, nonce: str, operation: str, target: str, size: int, digest: str) -> str:
    if len(key) != 32 or not HEX.fullmatch(nonce) or not HEX.fullmatch(digest) or \
       operation not in ("upload", "rollback") or target not in TARGETS or not 0 <= size <= MAX_IMAGE:
        raise ValueError("Invalid OTA request")
    canonical = f"FANARGB-OTA-1\n{nonce}\n{operation}\n{target}\n{size}\n{digest}".encode("ascii")
    return hmac.new(key, canonical, hashlib.sha256).hexdigest()


def inspect_ota(path: str, target: str) -> tuple[bytes, str]:
    file = Path(path)
    if file.suffix.lower() != ".bin" or not file.is_file() or file.stat().st_size > MAX_IMAGE:
        raise ValueError("Вибери OTA application firmware.bin")
    data = file.read_bytes()
    digest, _ = _inspect_application_bytes(data)
    markers = [t for t in TARGETS if t.encode("ascii") + b"\0" in data]
    if markers != [target]:
        raise ValueError("BIN не відповідає апаратному варіанту ESP32 або не має OTA")
    return data, digest


def _request(ip: str, method: str, path: str, body: bytes | None = None, headers=None) -> bytes:
    # http.client connects directly: no proxy, redirects, or credential URL.
    conn = http.client.HTTPConnection(address(ip), PORT, timeout=5 if method == "GET" else 30)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        result = response.read(513)
        if len(result) > 512 or response.status != 200:
            raise ValueError(f"OTA HTTP {response.status}: {result[:200].decode('ascii', 'replace')}")
        return result
    except ConnectionRefusedError as exc:
        raise ValueError(f"OTA {ip}:{PORT}: з'єднання відхилено; перевір OTA? та ENABLED") from exc
    except TimeoutError as exc:
        raise ValueError(f"OTA {ip}:{PORT}: тайм-аут; перевір доступність порту та стан ESP32") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise ValueError(f"OTA {ip}:{PORT}: {type(exc).__name__}; перевір стан ESP32 перед повтором") from exc
    finally:
        conn.close()


def probe_ota(ip: str, *, request=_request) -> tuple[str, str, int]:
    # Read-only availability and target check, without disclosing the OTA key.
    ip = address(ip)
    response = request(ip, "GET", "/ota/challenge")
    try:
        challenge = json.loads(response)
        nonce, target, limit = challenge["nonce"], challenge["target"], challenge["max"]
        if not HEX.fullmatch(nonce) or target not in TARGETS or type(limit) is not int or limit < 1024:
            raise ValueError("Некоректна відповідь OTA")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("ESP32 не підтвердив сумісний OTA API") from exc
    return nonce, target, limit


def perform(ip: str, key: str, path: str | None, *, request=_request, expected_sha256=None) -> str:
    ip = address(ip)
    secret = key_bytes(key)
    nonce, target, limit = probe_ota(ip, request=request)
    if path is None:
        operation, data, digest = "rollback", b"", "0"*64
    else:
        operation = "upload"
        data, digest = inspect_ota(path, target)
        if expected_sha256 is not None and digest!=expected_sha256:
            raise ValueError("OTA BIN змінився після перевірки GitHub SHA-256")
        if len(data) > limit:
            raise ValueError("Образ не поміщається в OTA-слот")
    mac = signature(secret, nonce, operation, target, len(data), digest)
    result = request(ip, "POST", "/ota/" + operation, data, {
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(data)), "X-OTA-Nonce": nonce,
        "X-OTA-SHA256": digest, "X-OTA-MAC": mac,
    })
    expected = b"UPDATE_ACCEPTED" if path is not None else b"ROLLBACK_ACCEPTED"
    if result != expected:
        raise ValueError("ESP32 не підтвердив вибір завантажувального слота")
    return "Образ прийнято; ESP32 перезапускається. Перевір версію та працездатність."
