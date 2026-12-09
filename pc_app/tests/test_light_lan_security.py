"""AEAD replay/direction/freshness and bounded credential persistence."""
import base64
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from pc_app.light.lan_security import COMMAND_LIMIT, FRAME_LIMIT, Pairing, PairingStore, SessionCipher, key_id

ID = '02a1b203dcfe'
TARGET = 'FANARGB-OTA-V1:ESP32C6-LIGHT-CDC'
CLIENT, DEVICE = '12' * 16, '34' * 16
PAIR = Pairing(ID, TARGET, bytes.fromhex('11' * 32))


def ready(client=CLIENT, device=DEVICE, identifier=ID, fingerprint=None):
    return (f'LANSEC READY V=1 DEVICE_ID={identifier} KEY_ID={fingerprint or key_id(PAIR.key)} '
            f'CLIENT={client} DEVICE={device}')


def response(text=b'OK LANSEC\r\n', counter=1, client=CLIENT, direction='D2C'):
    # Independent protocol-side derivation, not SessionCipher private helpers.
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=bytes.fromhex(client + DEVICE),
               info=f'FANARGB-LAN-SEC-1|{ID}|{direction}'.encode()).derive(PAIR.key)
    nonce = bytes.fromhex(DEVICE)[:8] + counter.to_bytes(4, 'big')
    aad = f'FANARGB-LAN-SEC-1|{ID}|{client}|{DEVICE}|{direction}|{counter}'.encode()
    encrypted = AESGCM(key).encrypt(nonce, text, aad)
    return f'LANSEC {counter} ' + base64.b64encode(encrypted).decode()


class LanSecurityTest(unittest.TestCase):
    def test_two_nonces_identity_and_fingerprint_are_bound_to_handshake(self):
        for line in (ready(client='56' * 16), ready(identifier='02a1b203dcff'),
                     ready(fingerprint='0' * 16), ready() + ' EXTRA=1'):
            with self.assertRaises(OSError):
                SessionCipher(PAIR, CLIENT, line)
        first = SessionCipher(PAIR, CLIENT, ready())
        second = SessionCipher(PAIR, '56' * 16, ready(client='56' * 16))
        self.assertNotEqual(first.request('LANSEC CONFIRM'), second.request('LANSEC CONFIRM'))
        self.assertEqual(first.reply(response()), ['OK LANSEC'])
        with self.assertRaises(OSError):
            second.reply(response())  # recording from another fresh client session

    def test_response_sequence_direction_tag_and_crlf_fail_closed(self):
        bad = [response(counter=2), response(direction='C2D'), response(b'OK LANSEC\n'),
               response(b'OK \x01\r\n'), response()[:-2] + 'AA', response().replace('LANSEC 1 ', 'LANSEC 01 ')]
        for envelope in bad:
            with self.subTest(envelope=envelope[:24]):
                cipher = SessionCipher(PAIR, CLIENT, ready())
                cipher.request('LANSEC CONFIRM')
                with self.assertRaises(OSError):
                    cipher.reply(envelope)
                with self.assertRaises(OSError):
                    cipher.request('VERSION?')  # uncertainty is terminal, no fallback/retry

    def test_only_one_outstanding_request_and_no_replay(self):
        cipher = SessionCipher(PAIR, CLIENT, ready())
        cipher.request('LANSEC CONFIRM')
        with self.assertRaises(OSError):
            cipher.request('VERSION?')
        self.assertEqual(cipher.reply(response()), ['OK LANSEC'])
        cipher.request('VERSION?')
        with self.assertRaises(OSError):
            cipher.reply(response())

    def test_bad_command_does_not_consume_counter_and_reply_is_bounded(self):
        cipher = SessionCipher(PAIR, CLIENT, ready())
        for command in ('', 'VERSION?\n', 'x' * (COMMAND_LIMIT + 1), 'nonascii °', 42):
            with self.assertRaises(ValueError):
                cipher.request(command)
        self.assertEqual(cipher.counter, 0)
        self.assertIsNone(cipher.pending)
        cipher.request('VERSION?')
        with self.assertRaises(OSError):
            cipher.reply(response(b'x' * 1407 + b'\r\n'))

    def test_maximum_atomic_command_fits_existing_encrypted_frame_limit(self):
        cipher = SessionCipher(PAIR, CLIENT, ready())
        self.assertEqual(COMMAND_LIMIT, 768)
        envelope = cipher.request('x' * COMMAND_LIMIT)
        self.assertLess(len(envelope) + 1, FRAME_LIMIT)
        self.assertEqual(cipher.reply(response()), ['OK LANSEC'])

    def test_pairing_file_is_atomic_scoped_bounded_and_has_no_enabled_policy(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'lan-pairings.json'
            store = PairingStore(path)
            store.save(PAIR)
            self.assertEqual(PairingStore(path).get(ID, TARGET), PAIR)
            self.assertIsNone(store.get(ID, TARGET.replace('CDC', 'UART')))
            document = json.loads(path.read_text())
            self.assertEqual(set(document), {'version', 'devices'})
            if os.name != 'nt':
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            document['devices'].append(document['devices'][0])
            path.write_text(json.dumps(document))
            with self.assertRaises(OSError):
                store.get(ID, TARGET)
            path.write_text(' ' * 8193)
            with self.assertRaises(OSError):
                store.get(ID, TARGET)
