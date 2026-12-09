"""Guarded Light update tests: all serial and ROM access is synthetic."""
from contextlib import nullcontext
from ipaddress import IPv4Address
import hashlib
import http.client
import json
import socket
import struct
from threading import Event, Thread
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zlib

from pc_app.tests.test_light_transport import ControllerWire


ELF = '5a' * 32
MAC = '6055f9f72ca2'


def app(variant='native_usb', *, chip=13, elf=ELF, release=2, pin_map=b'\xff' * 8, board=b''):
    descriptor = bytearray(256)
    struct.pack_into('<I', descriptor, 0, 0xabcd5432)
    descriptor[144:176] = bytes.fromhex(elf)
    tag = {'native_usb': 'CDC', 'uart': 'UART'}.get(variant, variant)
    ident = f'FANARGB-OTA-V1:ESP32C6-LIGHT-{tag}'.encode().ljust(40, b'\0')
    segment = descriptor + ident + pin_map + struct.pack('<I', release) + board + b'\0' * 1024
    segment += b'\0' * (-len(segment) % 4)
    header = bytearray(24)
    header[:4] = bytes([0xe9, 1, 2, 0x20])
    struct.pack_into('<I', header, 4, 0x40800824)
    struct.pack_into('<H', header, 12, chip)
    header[23] = 1
    image = header + struct.pack('<II', 0x42000020, len(segment)) + segment
    checksum = 0xef
    for byte in segment:
        checksum ^= byte
    image += b'\0' * (15 - len(image) % 16) + bytes([checksum])
    return bytes(image) + hashlib.sha256(image).digest()


def table(*, nvs_size=0x5000, flags=0):
    rows = (
        (1, 2, 0x9000, nvs_size, b'nvs', 0), (1, 0, 0xe000, 0x2000, b'otadata', 0),
        (0, 0x10, 0x10000, 0x140000, b'app0', 0), (0, 0x11, 0x150000, 0x140000, b'app1', flags),
        (1, 0x82, 0x290000, 0x160000, b'spiffs', 0), (1, 3, 0x3f0000, 0x10000, b'coredump', 0),
    )
    data = b''.join(struct.pack('<HBBII16sI', 0x50aa, *row) for row in rows)
    data += b'\xeb\xeb' + b'\xff' * 14 + hashlib.md5(data).digest()
    return data.ljust(0x1000, b'\xff')


def otadata(seq=2, state=2):
    row = struct.pack('<I20sII', seq, b'\xff' * 20, state,
                      zlib.crc32(struct.pack('<I', seq), 0xffffffff))
    return row.ljust(0x2000, b'\xff')


class ImageTest(unittest.TestCase):
    def test_c6_light_app_requires_external_hash_and_internal_structure(self):
        from pc_app.light.firmware_update import inspect_image

        raw = app()
        self.assertEqual(inspect_image(raw, hashlib.sha256(raw).hexdigest()).elf, ELF)
        self.assertEqual(inspect_image(raw, hashlib.sha256(raw).hexdigest()).variant, 'native_usb')
        invalid = (app(chip=9), raw + b'\xff' * 4096, b'\x00' * 32768 + raw,
                   raw[:-1] + bytes([raw[-1] ^ 1]), app('unrelated'))
        for image in invalid:
            with self.subTest(header=image[:16]), self.assertRaises(ValueError):
                inspect_image(image, hashlib.sha256(image).hexdigest())
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            inspect_image(raw, 'a' * 64)

    def test_actual_table_must_match_supported_layout_and_confirmed_slot(self):
        from pc_app.light.firmware_update import verified_slot

        self.assertEqual(verified_slot(table(), 0x150000, len(app())), 0x150000)
        self.assertEqual(verified_slot(table(), 0x10000, len(app())), 0x10000)
        for data, offset, size in ((table(nvs_size=0x6000), 0x150000, 1),
                                   (table(flags=1), 0x150000, 1),
                                   (table()[:-1], 0x150000, 1),
                                   (table(), 0x8000, 1), (table(), 0x10000, 0x140001),
                                   (table()[:-1] + b'\0', 0x150000, 1)):
            with self.assertRaises(ValueError):
                verified_slot(data, offset, size)


class OtaWireTest(unittest.TestCase):
    def test_raw_ota_request_has_no_client_auth_and_requires_exact_ack(self):
        from pc_app.light.firmware_update import FlashRefused, inspect_image, send_ota

        raw = app()
        digest = hashlib.sha256(raw).hexdigest()
        image = inspect_image(raw, digest)
        peer = IPv4Address('192.168.44.14')
        for response in (b'HTTP/1.1 200 OK\r\nContent-Length: 15\r\n\r\nUPDATE_ACCEPTED',
                         b'HTTP/1.1 302 Found\r\nLocation: http://other/\r\nContent-Length: 0\r\n\r\n',
                         b'HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nOK\r\n'):
            connection = Mock()
            connection.recv.side_effect = [response, b'']
            interface = SimpleNamespace(family=socket.AF_INET, address='192.168.44.12', netmask='255.255.255.0')
            with patch('psutil.net_if_addrs', return_value={'fixture': [interface]}), \
                    patch('pc_app.light.firmware_update.socket.create_connection', return_value=nullcontext(connection)) as dial:
                if response.endswith(b'UPDATE_ACCEPTED'):
                    send_ota(peer, image, 'a' * 128, 89000)
                else:
                    with self.assertRaises(FlashRefused):
                        send_ota(peer, image, 'a' * 128, 89000)
            dial.assert_called_once_with(('192.168.44.14', 8765), timeout=5.0, source_address=('192.168.44.12', 0))
            (head,), (payload,) = [args.args for args in connection.sendall.call_args_list]
            self.assertEqual(head.split(b'\r\n'), [b'POST /ota/upload HTTP/1.1', b'Host: 192.168.44.14:8765',
                f'Content-Length: {len(raw)}'.encode(), f'X-OTA-SHA256: {digest}'.encode(),
                b'X-OTA-Signature: ' + b'a' * 128, b'Connection: close', b'', b''])
            self.assertEqual(payload, raw)

    def test_ota_refuses_routed_or_ambiguous_ipv4_without_opening_socket(self):
        from pc_app.light.firmware_update import FlashRefused, inspect_image, send_ota

        raw = app()
        image = inspect_image(raw, hashlib.sha256(raw).hexdigest())
        addresses = [('192.168.45.10',), ('192.168.44.10', '192.168.44.11')]
        for values in addresses:
            interfaces = [SimpleNamespace(family=socket.AF_INET, address=value, netmask='255.255.255.0') for value in values]
            with patch('psutil.net_if_addrs', return_value={'fixture': interfaces}), \
                    patch('pc_app.light.firmware_update.socket.create_connection') as dial:
                with self.assertRaisesRegex(FlashRefused, 'directly connected'):
                    send_ota(IPv4Address('192.168.44.14'), image, 'a' * 128, 89000)
                dial.assert_not_called()

    def test_local_sender_omits_signature_and_never_substitutes_a_source(self):
        from pc_app.light.firmware_update import FlashRefused, inspect_image, send_ota

        raw = app()
        digest = hashlib.sha256(raw).hexdigest()
        image = inspect_image(raw, digest)
        peer, source = IPv4Address('192.168.44.14'), IPv4Address('192.168.44.21')
        connection = Mock()
        connection.recv.side_effect = [b'HTTP/1.1 200 OK\r\nContent-Length: 15\r\n\r\nUPDATE_ACCEPTED', b'']
        with patch('pc_app.light.firmware_update.ota_source') as select, \
             patch('pc_app.light.firmware_update.socket.create_connection', return_value=nullcontext(connection)) as dial:
            with self.assertRaises(FlashRefused):
                send_ota(peer, image, None, 44000)
            dial.assert_not_called()
            send_ota(peer, image, None, 44000, source=source)
            select.assert_not_called()
        dial.assert_called_once_with((str(peer), 8765), timeout=5.0, source_address=(str(source), 0))
        self.assertEqual([call.args[0] for call in connection.sendall.call_args_list], [
            (f'POST /ota/local HTTP/1.1\r\nHost: {peer}:8765\r\nContent-Length: {len(raw)}\r\n'
             f'X-OTA-SHA256: {digest}\r\nConnection: close\r\n\r\n').encode(), raw])


class FakeRom:
    CHIP_NAME = 'ESP32-C6'
    secure_download_mode = stub_is_disabled = False

    def __init__(self, data, *, mac=MAC, partitions=None, selector=None):
        self.data, self.mac, self.partitions = data, mac, table() if partitions is None else partitions
        self.calls = []
        self.selector = otadata() if selector is None else selector

    def read_mac(self):
        return tuple(bytes.fromhex(self.mac))

    def get_security_info(self):
        return {'flash_crypt_cnt': 0}

    def get_secure_boot_enabled(self):
        return False

    def run_stub(self):
        return self

    def flash_spi_attach(self, config):
        self.calls.append(('spi', config))

    def flash_set_parameters(self, size):
        self.calls.append(('size', size))

    def read_flash(self, start, length):
        self.calls.append(('read', start, length))
        if start == 0x8000:
            return self.partitions
        if start == 0xe000:
            return self.selector
        if length == 0x154:
            return app(elf='2a' * 32, release=1)[:length]
        return self.data

    def hard_reset(self):
        self.calls.append(('reset',))


class BootloaderTest(unittest.TestCase):
    def exercise(self, rom, write, flash_size: str | None = '4MB'):
        from pc_app.light.firmware_update import FlashTarget, flash_app, inspect_image

        raw = app()
        image = inspect_image(raw, hashlib.sha256(raw).hexdigest())
        target = FlashTarget(MAC, 'native_usb', 0x150000, '13', '2a' * 32, b'\xff' * 8, 1)
        phases = []
        fake_esptool = SimpleNamespace(detect_chip=Mock(return_value=rom))
        fake_cmds = SimpleNamespace(detect_flash_size=lambda _: flash_size, write_flash=write)
        fake_serial = SimpleNamespace(Serial=Mock(return_value=nullcontext(object())))
        with patch.dict('sys.modules', esptool=fake_esptool, **{'esptool.cmds': fake_cmds, 'serial': fake_serial}):
            flash_app('COM7', target, image, phases.append)
        self.assertEqual(phases, ['partition', 'write', 'verify'])

    def test_same_rom_session_writes_one_verified_app_and_reads_back_exact_bytes(self):
        rom = FakeRom(app())

        def write(session, args):
            self.assertIs(session, rom)
            self.assertFalse(args.erase_all or args.force or args.encrypt)
            self.assertEqual(session.WRITE_FLASH_ATTEMPTS, 1)
            self.assertEqual(args.flash_size, 'keep')
            (offset, stream), = args.addr_filename
            self.assertEqual((offset, stream.read()), (0x150000, app()))
            self.assertEqual(rom.calls[-3:], [('read', 0x8000, 0x1000), ('read', 0xe000, 0x2000),
                                              ('read', 0x150000, 0x154)])
            rom.calls.append(('write', offset))

        self.exercise(rom, write)
        self.assertEqual(rom.calls[-3:], [('write', 0x150000), ('read', 0x150000, len(app())), ('reset',)])

    def test_wrong_rom_identity_or_layout_never_writes(self):
        for rom in (FakeRom(app(), mac='aabbccddeeff'), FakeRom(app(), partitions=table(flags=1)),
                    FakeRom(app(), selector=otadata(seq=1)), FakeRom(app(), selector=otadata(state=1))):
            write = Mock()
            with self.assertRaises(ValueError):
                self.exercise(rom, write)
            write.assert_not_called()

    def test_eight_megabyte_chip_requires_the_same_verified_layout(self):
        rom = FakeRom(app())
        write = Mock()
        self.exercise(rom, write, '8MB')
        write.assert_called_once()
        self.assertIn(('size', 0x400000), rom.calls)
        broken = FakeRom(app(), partitions=table(flags=1))
        write = Mock()
        with self.assertRaises(ValueError):
            self.exercise(broken, write, '8MB')
        write.assert_not_called()

    def test_unknown_flash_sizes_are_rejected_before_write(self):
        for size in (None, '2MB', '16MB'):
            with self.subTest(size=size):
                rom, write = FakeRom(app()), Mock()
                with self.assertRaisesRegex(ValueError, 'Unsupported or unknown'):
                    self.exercise(rom, write, size)
                write.assert_not_called()
                self.assertEqual(rom.calls[-1], ('reset',))

    def test_wrong_readback_is_not_a_completed_flash(self):
        rom = FakeRom(b'wrong data')
        with self.assertRaisesRegex(ValueError, 'readback'):
            self.exercise(rom, Mock())
        self.assertEqual(rom.calls[-1], ('reset',))


class UpdateWire(ControllerWire):
    def __init__(self, *, elf=ELF, mac=MAC, variant='native_usb', running='0x150000', ready=True, version='14',
                 pin_map='ffffffffffffffff', ota_ip='-', trusted=False):
        super().__init__()
        wire_variant = {'native_usb': 'CDC', 'uart': 'UART'}[variant]
        self.fields = f'FW VERSION={version} TARGET=ESP32C6_LIGHT USB={wire_variant} USB_MAC={mac} USB_ELF={elf}'
        self.armed = False
        self.local = False
        self.ota = (f'OTA READY={int(ready)} TRUSTED={int(trusted)} TARGET=FANARGB-OTA-V1:ESP32C6-LIGHT-{wire_variant} '
                    f'IP={ota_ip} PORT=8765 ACTIVE={int(running, 0) if ready else 0} MAX={0x140000 if ready else 0} '
                    f'MAP_HEX={pin_map} VERSION={2 if elf == ELF else 1}')

    def write(self, payload):
        if payload == b'VERSION?\n':
            self.commands.append('VERSION?')
            self.out.append(self.fields.encode() + b'\r\n')
            return len(payload)
        if payload == b'OTA?\n':
            self.commands.append('OTA?')
            window = (44000 if self.local else 89000) if self.armed else 0
            mode = ' ARM_MODE=LOCAL' if self.armed and self.local else ''
            self.out.append(f'{self.ota} ARMED={int(self.armed)} WINDOW_MS={window}{mode}\r\n'.encode())
            return len(payload)
        if payload.startswith(b'OTA ARMLOCAL '):
            self.commands.append(payload.decode().strip())
            self.armed = self.local = True
            self.out.append(b'OK OTA_LOCAL_ARMED\n')
            return len(payload)
        if payload in (b'OTA ARM\n', b'OTA DISARM\n'):
            self.commands.append(payload.decode().strip())
            self.armed = payload == b'OTA ARM\n'
            self.local = False
            self.out.append(b'OK OTA_ARMED\n' if self.armed else b'OK OTA_DISARMED\n')
            return len(payload)
        return super().write(payload)


class LoanTest(unittest.TestCase):
    def make_controller(self, old, *new):
        from pc_app.light.transport import LightSerial

        wires = iter((old, *new))
        def open_wire(_):
            wire = next(wires, None)
            if wire is None:
                raise OSError('Synthetic port is absent.')
            return wire

        controller = LightSerial(lambda: [{'device': 'COM7', 'label': 'C6'}], open_wire,
                                 timeout=.01, firmware_reconnect_timeout=.04)
        controller.connect('COM7')
        self.addCleanup(controller.disconnect)
        self.addCleanup(controller.wait_for_firmware)
        return controller

    def test_closed_handle_and_all_other_actions_fenced_until_fresh_verified_version(self):
        from pc_app.light.firmware_update import inspect_image
        from pc_app.light.transport import RequestError

        first = UpdateWire(elf='ab' * 32, version='13')
        second = UpdateWire()
        controller = self.make_controller(first, second)
        offer = controller.inspect_firmware()
        active, release = Event(), Event()

        def flash(port, target, image, phase):
            self.assertTrue(first.closed)
            self.assertEqual((port, target.mac), ('COM7', MAC))
            phase('write')
            active.set()
            self.assertTrue(release.wait(2))

        raw = app()
        controller.start_firmware_update(offer['offer'], inspect_image(raw, hashlib.sha256(raw).hexdigest()), flash=flash)
        try:
            self.assertTrue(active.wait(1))
            state = controller.state()
            self.assertFalse(state['connected'])
            self.assertEqual(state['firmware']['phase'], 'write')
            self.assertEqual(second.commands, [])
            for call in (lambda: controller.connect('COM7'), controller.disconnect,
                         controller.inspect_firmware, lambda: controller.apply(1, 'brightness', 0)):
                with self.assertRaises(RequestError):
                    call()
        finally:
            release.set()
        controller.wait_for_firmware()
        state = controller.state()
        self.assertTrue(state['connected'])
        self.assertEqual((state['firmware']['phase'], state['firmware']['version']), ('complete', '14'))
        self.assertEqual(second.commands[:4], ['PING', 'VERSION?', 'OTA?', 'ARGBSTATE?'])

    def test_unknown_slot_is_not_an_offer(self):
        from pc_app.light.transport import RequestError

        controller = self.make_controller(UpdateWire(ready=False))
        with self.assertRaisesRegex(RequestError, 'unknown or differ'):
            controller.inspect_firmware()
        self.assertTrue(controller.state()['connected'])


class FirmwareHttpTest(unittest.TestCase):
    def setUp(self):
        from pc_app.light.server import create_server
        from pc_app.light.transport import LightSerial

        # Real reconnects allow startup confirmation before a DTR-capable open.
        # Dedicated boot-health tests verify that grace and its ordering.
        self.enterContext(patch('pc_app.light.firmware_update.wait_usb_boot_window'))
        self.raw = app()
        self.headers = {'Content-Type': 'application/octet-stream',
                        'X-Light-Image-SHA256': hashlib.sha256(self.raw).hexdigest()}
        self.old = UpdateWire(elf='ab' * 32, ota_ip='192.168.44.14', trusted=True)
        self.new = UpdateWire()
        wires = iter((self.old, self.new))
        controller = LightSerial(lambda: [{'device': 'COM7', 'label': 'C6'}], lambda _: next(wires), timeout=.02)
        self.flash = Mock()
        self.send_ota = Mock()
        controller.connect('COM7')
        self.server = create_server(controller, port=0, usb_flash=self.flash, openrgb_port=0, ota_send=self.send_ota)
        thread = Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        for cleanup in (self.server.server_close, controller.disconnect, controller.wait_for_firmware,
                        thread.join, self.server.shutdown):
            self.addCleanup(cleanup)

    def request(self, method, path, body=None, headers=None):
        client = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            client.request(method, path, body, {'Origin': self.server.origin, **(headers or {})})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_upload_requires_same_origin_bounded_binary_and_explicit_current_confirmation(self):
        uri = '/api/firmware/usb'
        self.assertEqual(self.request('POST', uri, self.raw, self.headers)[0], 400)
        status, data = self.request('POST', '/api/firmware/inspect', '{}', {'Content-Type': 'application/json'})
        self.assertEqual(status, 200)
        self.assertEqual(set(data), {'offer', 'port', 'variant', 'slot', 'board', 'version', 'release', 'ota_ready', 'ota_reason', 'local_ota_ready'})
        headers = {**self.headers, 'X-Light-USB-Confirm': data['offer']}
        for extra, code in (({'Origin': 'http://other.test'}, 403), ({'Host': 'other.test'}, 403),
                            ({'Content-Type': 'text/plain'}, 415), ({'Content-Length': '9999999'}, 413),
                            ({'Transfer-Encoding': 'chunked'}, 400), ({'X-Light-Image-SHA256': 'f' * 64}, 400)):
            with self.subTest(extra=extra):
                self.assertEqual(self.request('POST', uri, self.raw, headers | extra)[0], code)
        self.flash.assert_not_called()
        self.assertEqual(self.request('POST', uri, self.raw, headers)[0], 202)
        self.server.controller.wait_for_firmware()
        self.flash.assert_called_once()
        self.assertEqual(self.request('POST', uri, self.raw, headers)[0], 409)
        state = self.request('GET', '/api/state')[1]['firmware']
        self.assertEqual(state['phase'], 'complete')
        self.assertNotIn(MAC, repr(state))

    def test_automatic_compatibility_is_session_bound_and_never_prepares_an_update(self):
        uri = '/api/firmware/compatibility'
        session = self.request('GET', '/api/state')[1]['session']
        before = self.old.commands.copy()
        header = 'X-Light-USB-Session'
        self.assertEqual(self.request('GET', uri)[0], 400)
        self.assertEqual(self.request('GET', uri, headers={header: '0' * 32})[0], 409)
        self.assertEqual(self.old.commands, before)
        status, data = self.request('GET', uri, headers={header: session})
        self.assertEqual(status, 200)
        self.assertTrue(data['supported'] and data['manual'] and data['ota_ready'])
        self.assertEqual(self.old.commands[len(before):], ['VERSION?', 'OTA?'])
        self.assertEqual(set(data), {'supported', 'manual', 'port', 'variant', 'slot', 'board',
                                     'version', 'release', 'ota_ready', 'ota_reason', 'local_ota_ready'})
        self.assertIsNone(self.server.controller._firmware_offer)
        self.assertFalse(self.server.controller.state()['firmware']['active'])
        self.flash.assert_not_called()
        self.send_ota.assert_not_called()

    def publisher_headers(self):
        from cryptography.hazmat.primitives.asymmetric import ec, utils
        from cryptography.hazmat.primitives import hashes, serialization

        key = ec.generate_private_key(ec.SECP256R1())
        r, s = utils.decode_dss_signature(key.sign(self.raw, ec.ECDSA(hashes.SHA256())))
        pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint).hex()
        return {'X-Light-OTA-Signature': f'{r:064x}{s:064x}', 'X-Light-OTA-Publisher': pub}

    def signed_headers(self):
        _, offer = self.request('POST', '/api/firmware/inspect', '{}', {'Content-Type': 'application/json'})
        return {**self.headers, **self.publisher_headers(), 'X-Light-USB-Confirm': offer['offer']}

    def test_ota_requires_valid_publisher_signature_before_physical_usb_arm(self):
        self.new.ota = self.new.ota.replace('ACTIVE=1376256', 'ACTIVE=65536')
        headers = self.signed_headers()
        url = '/api/firmware/ota'
        self.assertEqual(self.request('POST', url, self.raw, headers | {'X-Light-OTA-Signature': '1' * 128})[0], 400)
        self.assertNotIn('OTA ARM', self.old.commands)
        self.send_ota.assert_not_called()
        self.assertEqual(self.request('POST', url, self.raw, headers)[0], 202)
        self.server.controller.wait_for_firmware()
        self.assertEqual(self.old.commands.count('OTA ARM'), 1)
        index = self.old.commands.index('OTA ARM')
        self.assertEqual(self.old.commands[index + 1:index + 3], ['VERSION?', 'OTA?'])
        self.send_ota.assert_called_once()
        self.assertEqual(str(self.send_ota.call_args.args[0]), '192.168.44.14')
        self.assertEqual(self.send_ota.call_args.args[1].data, self.raw)
        self.assertEqual(self.new.commands[:4], ['PING', 'VERSION?', 'OTA?', 'ARGBSTATE?'])
        state = self.request('GET', '/api/state')[1]['firmware']
        self.assertEqual((state['phase'], state['version'], state['method']), ('complete', '14', 'ota'))
        self.assertNotIn(headers['X-Light-OTA-Signature'], repr(state))
        self.flash.assert_not_called()

    def test_failed_ota_is_disarmed_does_not_retry_and_restores_old_build(self):
        self.new.fields = self.old.fields
        self.new.ota = self.old.ota
        self.send_ota.side_effect = TimeoutError('must not leak transport text')
        headers = self.signed_headers()
        self.assertEqual(self.request('POST', '/api/firmware/ota', self.raw, headers)[0], 202)
        self.server.controller.wait_for_firmware()
        self.send_ota.assert_called_once()
        self.assertEqual(self.old.commands.count('OTA ARM'), 1)
        self.assertEqual(self.old.commands.count('OTA DISARM'), 1)
        state = self.request('GET', '/api/state')[1]
        self.assertTrue(state['connected'])
        self.assertEqual(state['firmware']['phase'], 'failed')
        self.assertNotIn('must not leak', state['firmware']['error'])

    def test_ota_rejects_non_private_ip_before_arming(self):
        self.old.ota = self.old.ota.replace('192.168.44.14', '8.8.8.8')
        headers = self.signed_headers()
        self.assertEqual(self.request('POST', '/api/firmware/ota', self.raw, headers)[0], 409)
        self.assertNotIn('OTA ARM', self.old.commands)
        self.send_ota.assert_not_called()

    def test_local_ota_without_key_binds_usb_approval_and_verifies_reboot(self):
        from pc_app.light import firmware_update as firmware

        self.raw = app(board=firmware.BOARD_MARKER)
        digest = hashlib.sha256(self.raw).hexdigest()
        self.old.ota = self.old.ota.replace('TRUSTED=1', 'TRUSTED=0') + f' BOARD={firmware.WAVESHARE_BOARD} LOCAL=1'
        self.new.ota = self.new.ota.replace('ACTIVE=1376256', 'ACTIVE=65536') + f' BOARD={firmware.WAVESHARE_BOARD} LOCAL=1'
        url = '/api/firmware/ota/local'
        headers = self.headers | {'X-Light-Image-SHA256': digest}
        session = self.request('GET', '/api/state')[1]['session']
        hdr = {'X-Light-USB-Session': session}
        self.assertEqual(self.request('POST', url, self.raw, headers)[0], 400)
        self.assertEqual(self.request('POST', url, self.raw, headers | hdr)[0], 400)
        _, offer = self.request('POST', '/api/firmware/inspect', '{}', hdr | {'Content-Type': 'application/json'})
        headers |= hdr | {'X-Light-USB-Confirm': offer['offer']}
        self.assertEqual(self.request('POST', url, self.raw, headers | {'Origin': 'http://wrong.test'})[0], 403)
        self.assertEqual(self.request('POST', url, self.raw, headers | {'X-Light-Image-SHA256': 'f' * 64})[0], 400)
        self.assertEqual(self.request('POST', '/api/firmware/ota', self.raw, headers)[0], 400)
        self.assertEqual(self.request('POST', url, self.raw, headers | self.publisher_headers())[0], 400)
        self.send_ota.assert_not_called()
        with patch('pc_app.light.firmware_update.ota_source', return_value=IPv4Address('192.168.44.21')):
            self.assertEqual(self.request('POST', url, self.raw, headers)[0], 202)
            self.server.controller.wait_for_firmware()
        self.assertIn(f'OTA ARMLOCAL c0a82c15 {len(self.raw)} {digest}', self.old.commands)
        self.assertNotIn('OTA ARM', self.old.commands)
        self.send_ota.assert_called_once()
        self.assertEqual(self.send_ota.call_args.kwargs['source'], IPv4Address('192.168.44.21'))
        self.assertEqual(self.request('GET', '/api/state')[1]['firmware']['phase'], 'complete')
        self.flash.assert_not_called()

    def test_openrgb_drains_frames_on_both_sides_of_serial_loan(self):
        from pc_app.tests.test_light_openrgb import openrgb_packet

        entered, release = Event(), Event()
        received = Mock()

        def pause(port, target, image, phase):
            entered.set()
            if not release.wait(5):
                raise TimeoutError

        self.flash.side_effect = pause
        controller = self.server.controller
        bridge = self.server.openrgb
        assert bridge is not None
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender, patch.object(controller, 'stream_rgb', received):
            packet = openrgb_packet(1, b'\x12\x34\x56')
            status, offer = self.request('POST', '/api/firmware/inspect', '{}', {'Content-Type': 'application/json'})
            self.assertEqual(status, 200)
            try:
                status, _ = self.request('POST', '/api/firmware/usb', self.raw,
                                         {**self.headers, 'X-Light-USB-Confirm': offer['offer']})
                self.assertEqual(status, 202)
                self.assertTrue(entered.wait(1))
                sender.sendto(packet, bridge.address)
                self.assertTrue(self.request('GET', '/api/state')[1]['firmware']['active'])
                received.assert_not_called()
            finally:
                release.set()
                controller.wait_for_firmware()
            for _ in range(3):
                self.request('GET', '/api/state')
            received.assert_not_called()
            sender.sendto(packet, bridge.address)
            for _ in range(30):
                if received.called:
                    break
                Event().wait(.01)
            received.assert_called_once()

    def test_active_usb_update_takes_priority_over_an_older_failed_lan_update(self):
        entered, release = Event(), Event()

        def pause(port, target, image, phase):
            entered.set()
            if not release.wait(5):
                raise TimeoutError

        self.flash.side_effect = pause
        self.server.lan._firmware.update(active=False, phase='failed', error='Previous LAN update failed.')
        status, offer = self.request('POST', '/api/firmware/inspect', '{}', {'Content-Type': 'application/json'})
        self.assertEqual(status, 200)
        try:
            status, _ = self.request('POST', '/api/firmware/usb', self.raw,
                                     {**self.headers, 'X-Light-USB-Confirm': offer['offer']})
            self.assertEqual(status, 202)
            self.assertTrue(entered.wait(1))
            state = self.request('GET', '/api/state')[1]
            self.assertFalse(state['connected'])
            self.assertTrue(state['firmware']['active'])
            self.assertEqual(state['firmware']['method'], 'usb')
            self.assertEqual(state['lan']['firmware']['phase'], 'failed')
        finally:
            release.set()
            self.server.controller.wait_for_firmware()
        self.assertEqual(self.request('GET', '/api/state')[1]['firmware']['phase'], 'complete')

    @patch('pc_app.light.firmware_update.ota_source', return_value=IPv4Address('192.168.44.21'))
    def test_browser_ota_posts_only_to_loopback_and_waits_for_inactive_slot_readback(self, _source):
        try:
            from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError:
            self.skipTest('Playwright is not installed')
        from pc_app.light import firmware_update as firmware

        self.raw = app(board=firmware.BOARD_MARKER)
        self.headers['X-Light-Image-SHA256'] = hashlib.sha256(self.raw).hexdigest()
        self.old.ota = self.old.ota.replace('TRUSTED=1', 'TRUSTED=0') + f' BOARD={firmware.WAVESHARE_BOARD} LOCAL=1'
        self.new.ota = self.new.ota.replace('ACTIVE=1376256', 'ACTIVE=65536') + f' BOARD={firmware.WAVESHARE_BOARD} LOCAL=1'
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            page = browser.new_page(viewport={'width': 360, 'height': 780})
            requests = []
            page.on('request', lambda req: requests.append(req.url))
            page.goto(self.server.origin)
            page.get_by_role('button', name='Налаштування', exact=True).click()
            page.get_by_role('button', name='Прошивка', exact=True).click()
            page.get_by_text('Встановлення з файла', exact=True).click()
            expect(page.locator('#firmware-inspection')).to_have_text('Сумісність підтверджено')
            self.assertIn('COM7', page.locator('#firmware-inspection').get_attribute('title'))
            page.locator('#firmware-file').set_input_files({'name': 'fixture.bin', 'mimeType': 'application/octet-stream',
                                                           'buffer': self.raw})
            page.locator('#firmware-sha').fill(self.headers['X-Light-Image-SHA256'])
            ota = page.locator('#firmware-ota')
            expect(ota).to_be_disabled()
            expect(page.locator('#firmware-publisher, #firmware-signature')).to_have_count(0)
            page.locator('#firmware-confirm').check()
            expect(ota).to_be_enabled()
            self.send_ota.assert_not_called()
            ota.click()
            expect(page.locator('#firmware-progress')).to_have_text('Оновлено · версія 14', timeout=5500)
            self.assertIn(self.server.origin + '/api/firmware/ota/local', requests)
            self.assertTrue(all(url.startswith(self.server.origin + '/') for url in requests))
            self.send_ota.assert_called_once()
            self.flash.assert_not_called()

    def test_browser_real_loopback_requires_confirmation_and_renders_verified_result(self):
        try:
            from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError:
            self.skipTest('Playwright is not installed')
        entered, release = Event(), Event()

        def pause_flash(port, target, image, phase):
            phase('write')
            entered.set()
            if not release.wait(8):
                raise TimeoutError

        self.flash.side_effect = pause_flash
        initial_session = self.server.controller.state()['session']
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            page = browser.new_page(viewport={'width': 360, 'height': 780})
            errors, posts = [], []

            def update_posts(allowed_sessions):
                # Only these exact, session-bound hydration reads may interleave
                # with the update flow. A lighting write must never be filtered.
                read_payloads = {
                    self.server.origin + '/api/lighting': {'action': 'channel_get', 'value': {'channel': 1}},
                    self.server.origin + '/api/receivers/read': {},
                }
                result, seen_reads, update_sent = [], set(), False
                for request in tuple(posts):
                    if request.url in read_payloads:
                        self.assertEqual(request.post_data_json, read_payloads[request.url])
                        session = request.all_headers().get('x-light-usb-session')
                        self.assertIn(session, allowed_sessions)
                        self.assertNotIn((request.url, session), seen_reads)
                        seen_reads.add((request.url, session))
                        self.assertFalse(update_sent and session == initial_session,
                                         'No automatic read may use the loaned update session.')
                    else:
                        result.append(request)
                        update_sent |= request.url == self.server.origin + '/api/firmware/usb'
                return result

            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('request', lambda req: posts.append(req) if req.method == 'POST' else None)
            response = page.goto(self.server.origin)
            self.assertIn("default-src 'self'", response.headers['content-security-policy'])
            # This USB/OTA fixture deliberately does not advertise NETCFG.
            expect(page.locator('#settings-wifi-state')).to_have_text(
                'USB network configuration requires ESP32-C6 Light with NETCFG=1.')
            page.get_by_role('button', name='Налаштування', exact=True).click()
            with page.expect_response('**/api/wifi/read'):
                page.get_by_role('button', name='Wi-Fi / LAN', exact=True).click()
            page.get_by_role('button', name='Прошивка', exact=True).click()

            update = page.locator('#firmware-write')
            expect(update).to_be_hidden()
            expect(update).to_be_disabled()
            page.get_by_text('Встановлення з файла', exact=True).click()
            expect(page.locator('#firmware-inspection')).to_have_text('Сумісність підтверджено')
            self.assertIn('COM7', page.locator('#firmware-inspection').get_attribute('title'))
            page.locator('#firmware-file').set_input_files({'name': 'fixture.bin', 'mimeType': 'application/octet-stream',
                                                           'buffer': self.raw})
            page.locator('#firmware-sha').fill(self.headers['X-Light-Image-SHA256'])
            expect(update).to_be_disabled()
            page.locator('#firmware-confirm').check()
            expect(update).to_be_enabled()
            self.flash.assert_not_called()
            paths_before_reconnect = ['/api/wifi/read', '/api/wifi/read', '/api/firmware/inspect', '/api/firmware/usb']
            try:
                update.click()
                self.assertTrue(entered.wait(2))
                expect(page.locator('#firmware-progress')).to_have_text('Запис прошивки…', timeout=5500)
                expect(update).to_be_disabled()
                page.get_by_role('button', name='Wi-Fi / LAN', exact=True).click()
                self.assertEqual([r.url for r in update_posts({initial_session})],
                                 [self.server.origin + path for path in paths_before_reconnect])
                with page.expect_response('**/api/wifi/read'):
                    release.set()
            finally:
                release.set()
            page.get_by_role('button', name='Прошивка', exact=True).click()
            expect(page.locator('#firmware-progress')).to_have_text('Оновлено · версія 14', timeout=5500)
            self.assertEqual(errors, [])
            current_session = self.server.controller.state()['session']
            update_requests = update_posts({initial_session, current_session})
            self.assertEqual([r.url for r in update_requests], [self.server.origin + path for path in
                             [*paths_before_reconnect, '/api/wifi/read']])
            self.assertEqual(update_requests[0].post_data_json['session'], initial_session)
            self.assertEqual(update_requests[1].post_data_json['session'], initial_session)
            self.assertEqual(update_requests[-1].post_data_json['session'], current_session)
            self.assertNotEqual(initial_session, current_session)
            update_headers = update_requests[-2].all_headers()
            self.assertEqual(update_headers['origin'], self.server.origin)
            self.assertEqual(update_headers['x-light-image-sha256'], self.headers['X-Light-Image-SHA256'])
            self.flash.assert_called_once()
            self.send_ota.assert_not_called()
            self.assertEqual(self.flash.call_args.args[2].data, self.raw)
