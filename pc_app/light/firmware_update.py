"""ESP32-C6 Light app-only USB update. Never accept a flash plan from HTTP."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from io import BytesIO
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
import os
import re
import socket
import struct
import time
from types import SimpleNamespace
import zlib

PARTITION_ADDRESS = 0x8000
SECTOR = 0x1000
FLASH_SIZE = 0x400000
MAX_IMAGE = 0x140000
OTADATA_ADDRESS = 0xe000
VARIANTS = {'CDC': 'native_usb', 'UART': 'uart'}
TARGETS = {variant: f'FANARGB-OTA-V1:ESP32C6-LIGHT-{wire}' for wire, variant in VARIANTS.items()}
APP_PREFIX_SIZE = 0x154
WAVESHARE_BOARD = 'WAVESHARE_ESP32_C6_ZERO'
BOARD_MARKER = b'FANARGB-WS-C6-ZERO-V1'.ljust(24, b'\0')
SHA256 = re.compile(r'[a-f0-9]{64}')
MAC = re.compile(r'[a-f0-9]{12}')
PORT = re.compile(r'(?i:COM[1-9][0-9]{0,4})|/dev/(?:tty[A-Za-z0-9._-]+|cu\.[A-Za-z0-9._-]+)')
OTA_PORT = 8765
LAN_NETWORKS = tuple(map(IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
APP_SLOTS = (0x10000, 0x150000)
# Reopening a USB-UART handle can toggle DTR before the application can read
# health. Allow the 15 s firmware startup deadline and reboot margin first.
USB_OTA_BOOT_GRACE_SECONDS = 18.0
RECONNECT_SECONDS = 90.0
# Exact supported 4 MB Arduino layout (including the regions we never write).
LAYOUT = (
    (1, 2, 0x9000, 0x5000, b'nvs'), (1, 0, 0xe000, 0x2000, b'otadata'),
    (0, 0x10, 0x10000, MAX_IMAGE, b'app0'), (0, 0x11, 0x150000, MAX_IMAGE, b'app1'),
    (1, 0x82, 0x290000, 0x160000, b'spiffs'), (1, 3, 0x3f0000, 0x10000, b'coredump'),
)


class FlashRefused(ValueError):
    """A deliberate, safe-to-display preflight or verification failure."""


@dataclass(frozen=True)
class Image:
    data: bytes
    variant: str
    elf: str
    pin_map: bytes
    release: int
    board: str = ''


@dataclass(frozen=True)
class FlashTarget:
    mac: str
    variant: str
    slot: int
    version: str
    elf: str
    pin_map: bytes
    release: int
    board: str = ''
    boot_health: bool = False


def inspect_image(data: bytes, expected: str) -> Image:
    if not 1024 <= len(data) <= MAX_IMAGE:
        raise ValueError('Expected a bounded C6 Light application BIN, not a full recovery image.')
    if not SHA256.fullmatch(expected) or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('Application SHA-256 does not match the trusted build checksum.')
    if (data[0] != 0xe9 or not 1 <= data[1] <= 16 or data[12:14] != b'\x0d\x00'
            or data[2:4] != b'\x02\x20' or data[23] != 1):
        raise ValueError('Expected ESP32-C6 (4 MB, DIO, 80 MHz) with an appended image hash.')
    cursor, checksum = 24, 0xef
    identity, board = None, ''
    for index in range(data[1]):
        if cursor + 8 > len(data):
            raise ValueError('Invalid C6 image segment header.')
        address, length = struct.unpack_from('<II', data, cursor)
        cursor += 8
        if not length or length % 4 or cursor + length > len(data):
            raise ValueError('Invalid C6 image segment length.')
        segment = data[cursor:cursor + length]
        if index == 0 and 0x42000000 <= address < address + length <= 0x43000000 and cursor + length >= APP_PREFIX_SIZE:
            identity = _app_identity(data[:APP_PREFIX_SIZE])
            start = APP_PREFIX_SIZE - cursor
            if segment[start:start + len(BOARD_MARKER)] == BOARD_MARKER:
                board = WAVESHARE_BOARD
        for byte in segment:
            checksum ^= byte
        cursor += length
    end = (cursor + 16) & ~15
    if (end + 32 != len(data) or data[end - 1] != checksum
            or hashlib.sha256(data[:end]).digest() != data[end:]):
        raise ValueError('Invalid C6 app checksum, appended hash, or trailing bytes (full images are refused).')
    if identity is None:
        raise ValueError('No supported C6 Light application descriptor in the first mapped segment.')
    return Image(data, *identity, board)


def _app_identity(prefix):
    if (len(prefix) != APP_PREFIX_SIZE or prefix[0] != 0xe9 or prefix[12:14] != b'\x0d\x00'
            or prefix[0x20:0x24] != b'\x32\x54\xcd\xab'):
        raise ValueError('Missing ESP32-C6 application descriptor.')
    variant = next((name for name, tag in TARGETS.items() if prefix[0x120:0x148] == tag.encode().ljust(40, b'\0')), None)
    elf = prefix[176:208].hex()
    pin_map = prefix[0x148:0x150]
    release = int.from_bytes(prefix[0x150:0x154], 'little')
    pins = [pin for pin in pin_map if pin != 0xff]
    if (variant is None or elf == '0' * 64 or not release or len(set(pins)) != len(pins)
            or any(pin not in (0, 1, 2, 3, 18, 19, 20, 21, 22, 23) for pin in pins)):
        raise ValueError('Invalid C6 Light build identity, connector, ARGB pin map, or release counter.')
    return variant, elf, pin_map, release


def verified_slot(table: bytes, active_offset: int, image_size: int) -> int:
    # Compare the actual complete table, including MD5 and erased tail. This
    # rejects custom/encrypted/overlapping partitions instead of guessing.
    entries = b''.join(struct.pack('<HBBII16sI', 0x50aa, *row, 0) for row in LAYOUT)
    marker = b'\xeb\xeb' + b'\xff' * 14 + hashlib.md5(entries, usedforsecurity=False).digest()
    if table != (entries + marker).ljust(SECTOR, b'\xff'):
        raise FlashRefused('The actual C6 partition table is not the supported 4 MB Light layout.')
    if active_offset not in APP_SLOTS or not 0 < (image_size + SECTOR - 1) // SECTOR * SECTOR <= MAX_IMAGE:
        raise FlashRefused('Unknown active C6 slot or application exceeds the slot.')
    return active_offset


def _verify_boot_selector(raw: bytes, slot: int) -> None:
    if len(raw) != 2 * SECTOR:
        raise FlashRefused('Could not read the actual C6 boot selector.')
    stable = []
    for index in (0, SECTOR):
        entry = raw[index:index + 32]
        if entry == b'\xff' * 32 or (index == SECTOR and entry == b'\0' * 4 + b'\xff' * 28):
            continue  # Erased copy or the Arduino boot_app0 second-sector placeholder.
        sequence, _, state, crc = struct.unpack('<I20sII', entry)
        if not 0 < sequence < 0xffffffff or crc != zlib.crc32(entry[:4], 0xffffffff):
            raise FlashRefused('Invalid C6 boot selector checksum or sequence.')
        if state in (3, 4):  # Invalid or aborted.
            continue
        if state not in (2, 0xffffffff):  # Valid, or undefined (no rollback pending).
            raise FlashRefused('C6 has an unconfirmed or unsupported boot selector state.')
        stable.append(sequence)
    if not stable or ((max(stable) - 1) % 2 == 0) != (slot == 0x10000):
        raise FlashRefused('Actual C6 boot selector does not confirm the running app slot.')


def target_from_version(fields, read_ota, *, allow_armed=False) -> FlashTarget:
    if fields.get('TARGET') != 'ESP32C6_LIGHT':
        raise ValueError('Only ESP32-C6 Light is eligible for USB update.')
    mac, version, elf = (fields.get(key, '') for key in ('USB_MAC', 'VERSION', 'USB_ELF'))
    variant = VARIANTS.get(fields.get('USB'))
    if (not MAC.fullmatch(mac) or mac in ('0' * 12, 'f' * 12) or variant is None
            or not re.fullmatch(r'[0-9]{1,8}', version) or not SHA256.fullmatch(elf) or elf == '0' * 64):
        raise ValueError('This C6 build lacks USB update identity; use separate recovery/bootstrap instructions.')
    ota = read_ota()
    if (ota.get('READY') != '1' or ota.get('ARMED') not in (('0', '1') if allow_armed else ('0',))
            or ota.get('TARGET') != TARGETS[variant]
            or ota.get('MAX') != str(MAX_IMAGE) or ota.get('ACTIVE') not in {str(slot) for slot in APP_SLOTS}):
        raise ValueError('Running and next-boot app slots are unknown or differ, or LAN OTA is armed.')
    pin_map, release = ota.get('MAP_HEX', ''), ota.get('VERSION', '')
    if not re.fullmatch(r'[a-f0-9]{16}', pin_map) or not re.fullmatch(r'[0-9]{1,10}', release) or not 1 <= int(release) <= 0xffffffff:
        raise ValueError('C6 build metadata is incomplete.')
    board = WAVESHARE_BOARD if ota.get('BOARD') == WAVESHARE_BOARD else ''
    if fields.get('BOOT_HEALTH') not in (None, '0', '1'):
        raise ValueError('Unsupported C6 boot health capability.')
    return FlashTarget(mac, variant, int(ota['ACTIVE']), version, elf, bytes.fromhex(pin_map), int(release), board,
                       fields.get('BOOT_HEALTH') == '1')


def read_boot_health(wire, target):
    """Read fresh health bound to the already verified running application."""
    if not target.boot_health:
        return dict(supported=False, state='unsupported', rollback=None)
    line = wire._record('BOOTHEALTH?', 'BOOTHEALTH ')
    try:
        parts = [token.split('=', 1) for token in line.split()[1:]]
        fields = dict(parts)
        if (len(line) > 384 or len(fields) != len(parts)
                or fields.keys() != {'VERSION', 'STATE', 'REASON', 'RELEASE', 'ELF', 'ACTIVE', 'ROLLBACK', 'PENDING', 'UPTIME_MS'}
                or fields['VERSION'] != '1' or fields['STATE'] not in ('CHECKING', 'HEALTHY', 'FAILED')
                or re.fullmatch(r'[A-Z0-9_]{1,32}', fields['REASON']) is None
                or fields['ROLLBACK'] not in ('0', '1') or fields['PENDING'] not in ('0', '1')):
            raise ValueError
        numbers = {}
        for name in ('RELEASE', 'ACTIVE', 'UPTIME_MS'):
            if re.fullmatch(r'[0-9]{1,10}', fields[name]) is None or not 0 <= int(fields[name]) <= 0xffffffff:
                raise ValueError
            numbers[name] = int(fields[name])
        if ((numbers['RELEASE'], fields['ELF'], numbers['ACTIVE']) != (target.release, target.elf, target.slot)
                or fields['STATE'] == 'HEALTHY' and (fields['PENDING'] != '0' or fields['REASON'] != 'NONE')):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise FlashRefused('C6 boot health does not confirm the expected application.') from exc
    return dict(supported=True, state=fields['STATE'].lower(), reason=fields['REASON'],
                release=target.release, slot=hex(target.slot), rollback=fields['ROLLBACK'] == '1',
                pending=fields['PENDING'] == '1', uptime_ms=numbers['UPTIME_MS'])


def wait_boot_health(wire, target, deadline, observe):
    """Poll read-only health on the maintenance-owned connection; never reflash."""
    while True:
        status = read_boot_health(wire, target)
        observe(status)
        if status['state'] in ('healthy', 'unsupported'):
            return status
        if status['state'] == 'failed':
            raise FlashRefused('C6 startup self-check failed; the new application was not confirmed.')
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FlashRefused('C6 startup self-check did not finish before the verification deadline.')
        time.sleep(min(.2, remaining))


def wait_usb_boot_window():
    """Let pending OTA self-check/rollback finish before a possible DTR reset."""
    time.sleep(USB_OTA_BOOT_GRACE_SECONDS)


def ota_endpoint(status, *, armed=False, local=False, secure=False):
    try:
        address = IPv4Address(status.get('IP', '-'))
        window = status.get('WINDOW_MS', '')
        mode_ok = (status.get('SECURE') == '1' and status.get('BOARD') == WAVESHARE_BOARD if secure else
                   status.get('LOCAL') == '1' and status.get('BOARD') == WAVESHARE_BOARD
                   if local else status.get('TRUSTED') == '1')
        if (not mode_ok or status.get('READY') != '1' or status.get('PORT') != str(OTA_PORT)
                or status.get('ARM_MODE') != ('SECURE' if armed and secure else 'LOCAL' if armed and local else None)
                or status.get('ARMED') != str(int(armed)) or not any(address in net for net in LAN_NETWORKS)
                or not re.fullmatch(r'[0-9]{1,5}', window)
                or not (1000 <= int(window) <= (45000 if local or secure else 90000) if armed else int(window) == 0)):
            raise ValueError
    except ValueError as exc:
        reason = ('Paired OTA requires secure Waveshare firmware and private IPv4.' if secure else
                  'Local OTA needs updated Waveshare native USB firmware and private IPv4; check Wi-Fi and USB.'
                  if local else 'LAN OTA requires trusted, ready C6 firmware and private IPv4; check Wi-Fi and USB maintenance state.')
        raise FlashRefused(reason) from exc
    return address, int(window)


def verify_publisher(image, signature, publisher):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    if not re.fullmatch(r'[0-9a-f]{128}', signature) or not re.fullmatch(r'04[0-9a-f]{128}', publisher):
        raise ValueError('Expected a raw P-256 publisher signature and uncompressed public key in hex.')
    try:
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), bytes.fromhex(publisher))
        der = utils.encode_dss_signature(int(signature[:64], 16), int(signature[64:], 16))
        key.verify(der, image.data, ec.ECDSA(hashes.SHA256()))
    except (ValueError, InvalidSignature) as exc:
        raise ValueError('The application signature does not verify with the supplied publisher public key.') from exc


def ota_source(address):
    """Require exactly one local NIC address for a directly connected private subnet."""
    from psutil import net_if_addrs

    candidates = set()
    for interfaces in net_if_addrs().values():
        for entry in interfaces:
            if entry.family != socket.AF_INET or not entry.netmask:
                continue
            try:
                interface = IPv4Interface((entry.address, entry.netmask))
            except ValueError:
                continue
            if (any(interface.ip in net for net in LAN_NETWORKS) and address in interface.network
                    and address not in (interface.ip, interface.network.network_address, interface.network.broadcast_address)):
                candidates.add(interface.ip)
    if len(candidates) != 1:
        raise FlashRefused('LAN OTA requires a single directly connected PC IPv4 subnet matching the C6.')
    return candidates.pop()


def send_ota(address, image, signature, window_ms, *, source=None):
    """Send once to the numeric endpoint read from USB; never follow redirects."""
    deadline = time.monotonic() + window_ms / 1000 - 0.4
    if not isinstance(address, IPv4Address) or not any(address in net for net in LAN_NETWORKS):
        raise FlashRefused('The C6 LAN endpoint is not a private IPv4 address.')
    local = signature is None
    if local:
        if not isinstance(source, IPv4Address) or not any(source in net for net in LAN_NETWORKS):
            raise FlashRefused('Local OTA requires the PC IPv4 address approved over USB.')
    else:
        source = ota_source(address)

    def remaining():
        value = deadline - time.monotonic()
        if value <= 0:
            raise TimeoutError('OTA window expired.')
        return value

    path = '/ota/local' if local else '/ota/upload'
    auth = '' if local else f'X-OTA-Signature: {signature}\r\n'
    header = (f'POST {path} HTTP/1.1\r\nHost: {address}:{OTA_PORT}\r\n'
              f'Content-Length: {len(image.data)}\r\nX-OTA-SHA256: {hashlib.sha256(image.data).hexdigest()}\r\n'
              f'{auth}Connection: close\r\n\r\n').encode('ascii')
    with socket.create_connection((str(address), OTA_PORT), timeout=min(5.0, remaining()),
                                  source_address=(str(source), 0)) as connection:
        for payload in (header, image.data):
            connection.settimeout(remaining())
            connection.sendall(payload)
        response = bytearray()
        while len(response) < 2048:
            connection.settimeout(remaining())
            data = connection.recv(2048 - len(response))
            if not data:
                break
            response.extend(data)
    head, separator, body = bytes(response).partition(b'\r\n\r\n')
    status, _, fields = head.partition(b'\r\n')
    lengths = re.findall(rb'(?im)^content-length: ([0-9]+)\r?$', fields)
    if re.search(rb'(?im)^(?:transfer|content)-encoding:', fields):
        raise FlashRefused('C6 LAN response used unexpected encoding.')
    if (not separator or status != b'HTTP/1.1 200 OK' or lengths != [b'15'] or body != b'UPDATE_ACCEPTED'):
        raise FlashRefused('C6 LAN upload was refused or not acknowledged; do not automatically retry.')


def flash_app(port, target, image, phase):
    """Use a single OS serial handle for ROM identity, probe, write and verify."""
    from esptool import detect_chip  # pyright: ignore[reportMissingImports]
    from esptool.cmds import detect_flash_size, write_flash  # pyright: ignore[reportMissingImports]
    from serial import Serial  # pyright: ignore[reportMissingImports]

    if (not PORT.fullmatch(port) or (image.variant, image.pin_map) != (target.variant, target.pin_map)
            or (target.board and target.board != image.board)):
        raise FlashRefused('Unsupported USB endpoint, connector, or ARGB pin map.')
    with Serial(port=port, baudrate=115200, timeout=0.1, write_timeout=2,
                exclusive=True if os.name == 'posix' else None) as stream:
        rom = detect_chip(stream, connect_attempts=3)
        if (rom.CHIP_NAME != 'ESP32-C6' or rom.secure_download_mode
                or bytes(rom.read_mac()).hex() != target.mac):
            raise FlashRefused('Bootloader is not the same confirmed ESP32-C6.')
        try:
            count = rom.get_security_info().get('flash_crypt_cnt')
            if (type(count) is not int or count.bit_count() % 2 or rom.get_secure_boot_enabled()
                    or rom.stub_is_disabled):
                raise FlashRefused('Secure/encrypted flash or unavailable ROM stub; ordinary USB update is refused.')
            rom = rom.run_stub()
            phase('partition')
            rom.flash_spi_attach(0)
            detected_size = detect_flash_size(rom)
            if detected_size not in ('4MB', '8MB'):
                raise FlashRefused(f'Unsupported or unknown actual flash size: {detected_size!s}; expected 4 MB or 8 MB.')
            # Both supported geometries retain the same independently checked
            # 4 MB partition map. Never access the extra space on an 8 MB chip.
            rom.flash_set_parameters(FLASH_SIZE)
            slot = verified_slot(rom.read_flash(PARTITION_ADDRESS, SECTOR), target.slot, len(image.data))
            _verify_boot_selector(rom.read_flash(OTADATA_ADDRESS, 2 * SECTOR), slot)
            try:
                previous = _app_identity(rom.read_flash(slot, APP_PREFIX_SIZE))
            except ValueError as exc:
                raise FlashRefused('App slot does not contain a C6 Light build.') from exc
            if previous != (target.variant, target.elf, target.pin_map, target.release):
                raise FlashRefused('App slot does not contain the build reported before USB handoff.')
            if target.board and rom.read_flash(slot + APP_PREFIX_SIZE, len(BOARD_MARKER)) != BOARD_MARKER:
                raise FlashRefused('Actual C6 app slot does not contain the confirmed board marker.')
            # esptool 4.9 normally re-opens the port and retries from block zero.
            # That would lose our ROM identity and partition verification.
            rom.WRITE_FLASH_ATTEMPTS = 1
            phase('write')
            with BytesIO(image.data) as app_file:
                app_file.name = 'validated-c6-light-app.bin'
                args = SimpleNamespace(addr_filename=[(slot, app_file)], compress=True, no_compress=False,
                                       no_stub=False, force=False, encrypt=False, encrypt_files=None,
                                       erase_all=False, flash_mode='keep', flash_size='keep', flash_freq='keep')
                write_flash(rom, args)
            phase('verify')
            if rom.read_flash(slot, len(image.data)) != image.data:
                raise FlashRefused('C6 flash readback differs from the validated app.')
        except BaseException:
            try:
                rom.hard_reset()
            except Exception:
                pass  # Preserve the original failure; application reconnect reports its own result.
            raise
        rom.hard_reset()
