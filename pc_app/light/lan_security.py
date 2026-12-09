"""Paired C6 management: bounded, directional AEAD and a PC-local key store.

The pairing key is installed over the verified physical USB session. It never
appears in HTTP state, diagnostic exports or a LAN plaintext command.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..lan_control import C6_TARGETS

FRAME_LIMIT = 2048
COMMAND_LIMIT = 768
REPLY_LIMIT = 1408
DOMAIN = 'FANARGB-LAN-SEC-1'
HEX_ID = re.compile(r'[0-9a-f]{12}')
HEX_KEY = re.compile(r'[0-9a-f]{64}')
HEX_NONCE = re.compile(r'[0-9a-f]{32}')


def key_id(key):
    if not isinstance(key, bytes) or len(key) != 32:
        raise ValueError('A LAN pairing key must contain 32 bytes.')
    return hashlib.sha256(key).hexdigest()[:16]


@dataclass(frozen=True)
class Pairing:
    device_id: str
    target: str
    key: bytes

    def __post_init__(self):
        if (not HEX_ID.fullmatch(self.device_id) or self.device_id in ('0' * 12, 'f' * 12)
                or self.target not in C6_TARGETS):
            raise ValueError('Invalid paired controller identity.')
        key_id(self.key)


class PairingStore:
    """Atomic PC-local credentials; POSIX 0600, Windows profile ACL inheritance.

    This file is not encrypted at rest. Windows deployments rely on the user's
    LocalAppData permissions. No enabled/reconnect policy is kept here.
    """

    def __init__(self, path: Path | None):
        self.path = path
        self._memory = {}

    def _load(self):
        if self.path is None:
            return self._memory.copy()
        try:
            with self.path.open('rb') as source:
                raw = source.read(8193)
        except FileNotFoundError:
            return {}
        if len(raw) > 8192:
            raise OSError('The local LAN pairing store is invalid.')
        try:
            doc = json.loads(raw)
            if doc.keys() != {'version', 'devices'} or doc['version'] != 1 or not isinstance(doc['devices'], list) or len(doc['devices']) > 16:
                raise ValueError
            result = {}
            for row in doc['devices']:
                if row.keys() != {'device_id', 'target', 'key'} or not HEX_KEY.fullmatch(row['key']):
                    raise ValueError
                entry = Pairing(row['device_id'], row['target'], bytes.fromhex(row['key']))
                identity = (entry.device_id, entry.target)
                if identity in result:
                    raise ValueError
                result[identity] = entry
            return result
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise OSError('The local LAN pairing store is invalid.') from exc

    def get(self, identifier, target):
        return self._load().get((identifier, target))

    def save(self, pairing):
        if not isinstance(pairing, Pairing):
            raise ValueError('Expected a verified pairing identity.')
        entries = self._load()
        entries[pairing.device_id, pairing.target] = pairing
        if len(entries) > 16:
            raise OSError('The local LAN pairing store is full.')
        if self.path is None:
            self._memory = entries
            return
        payload = {'version': 1, 'devices': [dict(device_id=row.device_id, target=row.target, key=row.key.hex())
                                           for row in entries.values()]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent, delete=False) as output:
                temporary = Path(output.name)
                if os.name != 'nt':
                    os.chmod(temporary, 0o600)
                json.dump(payload, output, separators=(',', ':'))
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


class SessionCipher:
    """Exactly one response per request; any uncertainty permanently retires it."""

    def __init__(self, pairing, client_nonce, ready):
        if not isinstance(pairing, Pairing) or not HEX_NONCE.fullmatch(client_nonce):
            raise ValueError('Invalid secure LAN setup.')
        match = re.fullmatch(r'LANSEC READY V=1 DEVICE_ID=([0-9a-f]{12}) KEY_ID=([0-9a-f]{16}) '
                             r'CLIENT=([0-9a-f]{32}) DEVICE=([0-9a-f]{32})', ready)
        if (match is None or match[1] != pairing.device_id or match[2] != key_id(pairing.key)
                or match[3] != client_nonce):
            raise OSError('The paired LAN identity or fresh handshake did not match.')
        self.identity, self.client, self.device = pairing.device_id, client_nonce, match[4]
        salt = bytes.fromhex(self.client + self.device)
        self._ciphers = {direction: AESGCM(HKDF(algorithm=hashes.SHA256(), length=32, salt=salt,
                             info=f'{DOMAIN}|{self.identity}|{direction}'.encode('ascii')).derive(pairing.key))
                         for direction in ('C2D', 'D2C')}
        self.counter = 0
        self.pending = None
        self.failed = False

    def _nonce(self, counter):
        return bytes.fromhex(self.device)[:8] + counter.to_bytes(4, 'big')

    def _aad(self, direction, counter):
        return f'{DOMAIN}|{self.identity}|{self.client}|{self.device}|{direction}|{counter}'.encode('ascii')

    def request(self, command):
        if self.failed or self.pending is not None or self.counter == 0xffffffff:
            raise OSError('The secure LAN session cannot accept another request.')
        if (not isinstance(command, str) or not 1 <= len(command) <= COMMAND_LIMIT
                or any(not 32 <= ord(char) <= 126 for char in command)):
            raise ValueError('Invalid secure LAN command.')
        self.counter += 1
        self.pending = self.counter
        ciphertext = self._ciphers['C2D'].encrypt(self._nonce(self.counter), command.encode('ascii'),
                                                 self._aad('C2D', self.counter))
        return f'LANSEC {self.counter} {base64.b64encode(ciphertext).decode("ascii")}'

    def reply(self, envelope):
        try:
            if self.failed or self.pending is None or not isinstance(envelope, str) or len(envelope) > FRAME_LIMIT - 1:
                raise ValueError
            match = re.fullmatch(r'LANSEC ([1-9][0-9]{0,9}) ([A-Za-z0-9+/]+={0,2})', envelope)
            if match is None or int(match[1]) != self.pending:
                raise ValueError
            encrypted = base64.b64decode(match[2], validate=True)
            if (len(encrypted) < 17 or len(encrypted) > REPLY_LIMIT + 16
                    or base64.b64encode(encrypted).decode('ascii') != match[2]):
                raise ValueError
            plain = self._ciphers['D2C'].decrypt(self._nonce(self.pending), encrypted, self._aad('D2C', self.pending))
            if not plain.endswith(b'\r\n') or any(byte not in (10, 13) and not 32 <= byte <= 126 for byte in plain):
                raise ValueError
            self.pending = None
            return plain.decode('ascii').splitlines()
        except (ValueError, InvalidTag, UnicodeError) as exc:
            self.failed = True
            raise OSError('Secure LAN reply authentication or sequence failed.') from exc
