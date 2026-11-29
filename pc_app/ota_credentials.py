"""Protect the automatically provisioned OTA credential with Windows DPAPI.

No plaintext credential is stored in QSettings or portable backups.
DPAPI uses the current Windows user scope; there is no insecure fallback.
"""
from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

try:
    from .lan_ota import key_bytes
except ImportError:
    from lan_ota import key_bytes

SETTING = "otaCredentialDpapiV1"
CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data: bytes, *, encrypt: bool) -> bytes:
    if sys.platform != "win32":
        raise ValueError("Захищене збереження OTA доступне у Windows")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ptr = ctypes.POINTER(_Blob)
    common = [ptr, ctypes.c_void_p, ptr, ctypes.c_void_p, ctypes.c_void_p,
              wintypes.DWORD, ptr]
    crypt.CryptProtectData.argtypes = common
    crypt.CryptProtectData.restype = wintypes.BOOL
    crypt.CryptUnprotectData.argtypes = common
    crypt.CryptUnprotectData.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    dest = _Blob()
    fn = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    try:
        if not fn(ctypes.byref(source), None, None, None, None,
                  CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(dest)):
            raise ValueError("Windows не дозволив обробити захищені дані OTA")
        return ctypes.string_at(dest.pbData, dest.cbData)
    finally:
        ctypes.memset(buf, 0, len(data))
        if dest.pbData:
            ctypes.memset(dest.pbData, 0, dest.cbData)
            kernel.LocalFree(ctypes.cast(dest.pbData, ctypes.c_void_p))


def protect(key: str) -> str:
    return base64.b64encode(_dpapi(key_bytes(key), encrypt=True)).decode("ascii")


def unprotect(value: str) -> str:
    try:
        if not value or len(value) > 16384:
            raise ValueError()
        raw = _dpapi(base64.b64decode(value, validate=True), encrypt=False)
        if len(raw) != 32:
            raise ValueError()
        key = raw.hex()
        key_bytes(key)
        return key
    except (ValueError, TypeError, OSError) as exc:
        raise ValueError("Підготуй OTA через USB на цьому комп’ютері") from exc
