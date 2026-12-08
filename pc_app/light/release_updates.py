"""Bounded discovery and verified raw assets for Light (never legacy S3 ZIPs)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import ssl
import struct
import tempfile
from threading import Event, Lock, Thread
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener

import pefile  # pyright: ignore[reportMissingImports]

from . import firmware_update as firmware
from .layout import parse_json

BOARD = firmware.WAVESHARE_BOARD
WINDOWS_LIMIT = 180 * 1024 * 1024
CHECK_SECONDS = 30 * 60
FETCH_SECONDS = 60
OFFER_SECONDS = CHECK_SECONDS + 90
API_LIMIT = 4 * 1024 * 1024
MANIFEST_LIMIT = 8192
COMMIT = re.compile(r'[0-9a-f]{40}')
SEMVER = re.compile(r'(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})')
COUNTER = re.compile(r'[1-9][0-9]{0,9}')


@dataclass(frozen=True)
class Channel:
    key: str
    repo: str
    prefix: str
    asset: str
    limit: int
    board: str
    transport: str

    @property
    def manifest(self):
        return self.asset + '.json'

    @property
    def api(self):
        return f'https://api.github.com/repos/{self.repo}/releases?per_page=100'

    def version(self, text):
        if not isinstance(text, str):
            return None
        if self == WINDOWS:
            match = SEMVER.fullmatch(text)
            parts = tuple(map(int, match.groups())) if match else ()
            return parts if parts and max(parts) <= 65535 else None
        return (int(text),) if COUNTER.fullmatch(text) and int(text) <= 0xffffffff else None


WINDOWS = Channel('windows', 'Abstinence6/ESP32S3-8Fan-8ARGB-Software',
                  'light-windows-v', 'FanARGBLight.exe', WINDOWS_LIMIT, 'windows-x64', 'portable-exe')
FIRMWARE = {variant: Channel(variant, 'Abstinence6/ESP32S3-8Fan-8ARGB-Firmware',
                             'light-waveshare-c6-zero-r', f'FanARGBLight-Waveshare-C6-Zero-{wire}-app.bin',
                             firmware.MAX_IMAGE, BOARD, variant)
            for variant, wire in (('native_usb', 'CDC'), ('uart', 'UART'))}


@dataclass(frozen=True)
class Release:
    version: str
    commit: str
    size: int
    digest: str
    elf: str = ''
    pin_map: str = ''
    signature: str = ''

    def metadata(self, channel):
        fields = dict(schema=1, repo=channel.repo, tag=channel.prefix + self.version,
                      component=channel.key, version=self.version, commit=self.commit, file=channel.asset,
                      size=self.size, sha256=self.digest, board=channel.board, transport=channel.transport)
        if channel != WINDOWS:
            fields.update(elf=self.elf, pin_map=self.pin_map, signature=self.signature, image='app-only')
        return fields


@dataclass(frozen=True)
class Download:
    release: Release
    path: Path


def asset_redirect(url):
    split = urlsplit(url)
    return (split.scheme == 'https' and split.netloc == 'release-assets.githubusercontent.com'
            and split.path.startswith('/github-production-release-asset/') and not split.fragment
            and not any(ord(c) < 33 or ord(c) == 127 or c == '\\' for c in url))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_github(url, limit, deadline):
    """Requests are derived from fixed repository paths; only one CDN redirect is allowed."""
    api = url.startswith('https://api.github.com/')
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context()), NoRedirect())

    def open_url(address):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return opener.open(Request(address, headers={'User-Agent': 'FanARGBLight-Updater/1',
                           'Accept': 'application/vnd.github+json' if api else 'application/octet-stream',
                           'Accept-Encoding': 'identity'}), timeout=min(left, 5.0))

    try:
        try:
            response = open_url(url)
        except HTTPError as exc:
            with exc:
                locations = exc.headers.get_all('Location', [])
                if (api or exc.code not in (301, 302, 303, 307, 308) or len(locations) != 1
                        or not asset_redirect(locations[0])):
                    raise
            response = open_url(locations[0])
        with response:
            lengths = response.headers.get_all('Content-Length', [])
            if (response.status != 200 or response.headers.get_all('Content-Encoding')
                    or len(lengths) > 1 or (lengths and
                    (not re.fullmatch(r'[0-9]{1,10}', lengths[0]) or int(lengths[0]) > limit))):
                raise ValueError('Unexpected GitHub response or size.')
            result = bytearray()
            while time.monotonic() < deadline:
                part = response.read1(min(65536, limit - len(result) + 1))
                if not part:
                    return bytes(result)
                result.extend(part)
                if len(result) > limit:
                    raise ValueError('GitHub response exceeds the download size limit.')
            raise TimeoutError
    except HTTPError as exc:
        with exc:
            raise ValueError(f'GitHub Releases returned HTTP {exc.code}; retry will be scheduled.') from None
    except (OSError, HTTPException):
        raise ValueError('GitHub Releases is offline or timed out; retry will be scheduled.') from None


def check_exe(data):
    # Reject renamed archives and images for the wrong machine or optional header.
    def invalid():
        return ValueError('Expected a portable x64 Windows EXE.')
    if len(data) < 512 or data[:2] != b'MZ':
        raise invalid()
    offset = struct.unpack_from('<I', data, 0x3c)[0]
    if not 64 <= offset <= len(data) - 264:
        raise invalid()
    magic, machine, sections, size, flags, optional = struct.unpack_from('<4sHH12xHHH', data, offset)
    if ((magic, machine, size, optional) != (b'PE\0\0', 0x8664, 240, 0x20b) or not 0 < sections <= 96
            or flags & 0x2002 != 2 or offset + 264 + 40 * sections > len(data)):
        raise invalid()


def verify_windows_identity(data, release):
    """Bind the release and installed JSON identity to the PE VERSIONINFO."""
    check_exe(data)
    product, filename = b'FanARGBLight', WINDOWS.asset.encode('ascii')
    version, commit = release.version.encode('ascii'), release.commit.encode('ascii')
    expected = {b'ProductName': product, b'OriginalFilename': filename, b'FileVersion': version,
                b'ProductVersion': version, b'SourceCommit': commit}
    parts = (0, 0, 0) if release.version == 'development' else WINDOWS.version(release.version)
    if parts is None or len(parts) != 3:
        raise ValueError('Invalid Windows release version.')
    ms, ls = parts[0] << 16 | parts[1], parts[2] << 16
    try:
        with pefile.PE(data=data, fast_load=True) as image:
            image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']])
            [fixed] = image.VS_FIXEDFILEINFO
            [block] = image.FileInfo
            [table] = [table for child in block if child.Key == b'StringFileInfo' for table in child.StringTable]
            if ((fixed.Signature, fixed.FileVersionMS, fixed.FileVersionLS, fixed.ProductVersionMS,
                 fixed.ProductVersionLS, fixed.FileType) == (0xFEEF04BD, ms, ls, ms, ls, 1)
                    and all(table.entries.get(key) == value for key, value in expected.items())):
                return
    except (pefile.PEFormatError, AttributeError, ValueError, IndexError, struct.error):
        pass
    raise ValueError('The EXE does not match the native Light identity and version.')


def parse_windows_identity(raw, *, development=False):
    record = parse_json(raw.decode('utf-8'))
    if not isinstance(record, dict) or record.keys() != {'product', 'version', 'commit'}:
        raise ValueError('Invalid bundled Light build identity.')
    version, commit = record['version'], record['commit']
    if (record['product'] != 'FanARGBLight' or not isinstance(commit, str)
            or not (WINDOWS.version(version) is not None and COMMIT.fullmatch(commit)
                    or development and (version, commit) == ('development', 'unknown'))):
        raise ValueError('Invalid bundled Light build identity.')
    return version, commit


def _record(channel, tag, version, raw, size):
    obj = parse_json(raw.decode('utf-8'))
    if not isinstance(obj, dict):
        raise ValueError('Invalid Light release manifest.')
    commit, digest = obj.get('commit'), obj.get('sha256')
    if (type(obj.get('schema')) is not int or type(obj.get('size')) is not int or not 512 <= size <= channel.limit
            or obj.get('size') != size or obj.get('version') != version or tag != channel.prefix + version
            or not isinstance(commit, str) or not COMMIT.fullmatch(commit)
            or not isinstance(digest, str) or not firmware.SHA256.fullmatch(digest)):
        raise ValueError('Invalid Light release manifest identity or checksum.')
    record = Release(version, commit, size, digest, obj.get('elf', ''), obj.get('pin_map', ''), obj.get('signature', ''))
    if obj != record.metadata(channel):
        raise ValueError('Invalid Light release manifest identity or checksum.')
    if channel != WINDOWS and not all(isinstance(value, str) and re.fullmatch(pattern, value) for value, pattern in
            ((record.elf, '[0-9a-f]{64}'), (record.pin_map, '[0-9a-f]{16}'), (record.signature, '(?:[0-9a-f]{128})?'))):
        raise ValueError('Invalid C6 release identity or publisher signature.')
    return record


def verify(channel, release, data, publisher=''):
    if len(data) != release.size or hashlib.sha256(data).hexdigest() != release.digest:
        raise ValueError('Light release asset checksum or size does not match.')
    if channel == WINDOWS:
        verify_windows_identity(data, release)
        return None
    image = firmware.inspect_image(data, release.digest)
    if (image.variant, image.pin_map.hex(), image.elf, str(image.release), image.board) != (
            channel.transport, release.pin_map, release.elf, release.version, channel.board):
        raise ValueError('C6 BIN differs from the app-only board/connector/release manifest.')
    if release.signature:
        firmware.verify_publisher(image, release.signature, publisher)
    return image


def _releases(channel, rows):
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError('Invalid GitHub Releases list.')
    base = f'https://github.com/{channel.repo}/releases'
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        tag = row.get('tag_name')
        if (not isinstance(tag, str) or not tag.startswith(channel.prefix) or row.get('draft') is not False
                or row.get('prerelease') is not False or row.get('html_url') != f'{base}/tag/{tag}'):
            continue
        version = tag[len(channel.prefix):]
        order = channel.version(version)
        if order is None or not isinstance(row.get('assets'), list) or len(row['assets']) > 64:
            continue
        try:
            published = datetime.strptime(row.get('published_at', ''), '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
        if published > datetime.now(timezone.utc) + timedelta(minutes=10):
            continue
        matches = {}
        for name, limit in ((channel.asset, channel.limit), (channel.manifest, MANIFEST_LIMIT)):
            assets = [a for a in row['assets'] if isinstance(a, dict) and a.get('name') == name]
            url = f'{base}/download/{tag}/{name}'
            if len(assets) != 1:
                break
            asset = assets[0]
            size = asset.get('size')
            if (type(size) is not int or not 0 < size <= limit or asset.get('state') != 'uploaded'
                    or asset.get('browser_download_url') != url):
                break
            digest = asset.get('digest')
            if digest is not None and (not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest)):
                break
            matches[name] = url, size, digest
        else:
            if order in seen:
                raise ValueError('Duplicate Light release version.')
            seen.add(order)
            yield order, version, tag, matches[channel.asset], matches[channel.manifest]


def read_asset(path, limit):
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Cached asset exceeds the download size limit.')
    return data


def _store(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.partial-', delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.close()
            temp.replace(path)
        finally:
            tmp.close()
            temp.unlink(missing_ok=True)


def cache_path():
    root = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.cache')
    return root / 'FanARGBLight' / 'releases-v1'


def discover(channel, current, cache, *, pin_map='', current_elf='', publisher='', fetch=fetch_github):
    floor = channel.version(current)
    if floor is None:
        return None
    if channel != WINDOWS:
        if not re.fullmatch(r'[0-9a-f]{16}', pin_map):
            return None
        # Separate replay floors for pin-map and trust domains on the same connector.
        trust = hashlib.sha256(bytes.fromhex(publisher)).hexdigest() if publisher else 'unsigned'
        cache = cache / (pin_map + '-' + trust)
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    receipt = cache / (channel.manifest + '.receipt')
    path = cache / channel.asset
    previous, digest = None, None
    if receipt.exists():
        obj = parse_json(read_asset(receipt, MANIFEST_LIMIT).decode('utf-8'))
        previous, digest = channel.version(obj['version']), obj['sha256']
        if previous is None or not isinstance(digest, str) or not firmware.SHA256.fullmatch(digest):
            raise ValueError('Invalid local replay protection record.')
    deadline = time.monotonic() + FETCH_SECONDS
    rows = json.loads(fetch(channel.api, API_LIMIT, deadline))
    for order, version, tag, asset, manifest in sorted(_releases(channel, rows), reverse=True):
        if order <= floor or (previous is not None and order < previous):
            break
        raw = fetch(manifest[0], manifest[1], deadline)
        if (len(raw) != manifest[1] or (manifest[2] is not None and
                manifest[2] != 'sha256:' + hashlib.sha256(raw).hexdigest())):
            raise ValueError('Incomplete Light release manifest or GitHub checksum mismatch.')
        record = _record(channel, tag, version, raw, asset[1])
        if asset[2] is not None and asset[2] != 'sha256:' + record.digest:
            raise ValueError('GitHub asset checksum and Light manifest do not match.')
        if channel != WINDOWS and (record.pin_map != pin_map or record.elf == current_elf):
            continue
        if previous == order and record.digest != digest:
            raise ValueError('Previously verified GitHub release was replaced; refusing it.')
        try:
            data = read_asset(path, channel.limit)
            verify(channel, record, data, publisher)
        except (ValueError, OSError):
            data = fetch(asset[0], record.size, deadline)
            verify(channel, record, data, publisher)
            _store(path, data)
        _store(receipt, json.dumps({'version': version, 'sha256': record.digest}).encode())
        return Download(record, path)
    return None


class ReleasePoll:
    """One worker per component. The loopback thread only consumes snapshots."""
    def __init__(self, channel, cache, fetch=fetch_github):
        self.channel, self.cache, self.fetch = channel, cache, fetch
        self.lock, self.closed = Lock(), Event()
        self.target, self.download, self.state = None, None, 'waiting'
        self.generation, self.next_check, self.expires, self.failures = 0, 0., 0., 0
        self.worker_deadline = 0.
        self.worker = None

    def request_check(self):
        """Schedule a fresh check without replacing or duplicating a worker."""
        with self.lock:
            if self.closed.is_set() or self.target is None or self.worker is not None:
                return False
            self.next_check = 0.
            return True

    def poll(self, target):
        with self.lock:
            if target != self.target:
                self.target, self.download, self.state = target, None, 'waiting'
                self.generation += 1
                self.next_check, self.failures = 0., 0
            now = time.monotonic()
            if self.worker is not None:
                if self.state in ('checking', 'waiting') and target is not None and now >= self.worker_deadline:
                    self.generation += 1  # Discard any late network response.
                    self.state = 'unavailable'
                    self.next_check = now + 60
                return
            if self.closed.is_set() or target is None or now < self.next_check:
                return
            self.state = 'checking'
            self.worker_deadline = now + FETCH_SECONDS + 8
            self.worker = Thread(target=self._check, args=(self.generation, *target), daemon=True,
                                 name=f'light-release-{self.channel.key}')
            try:
                self.worker.start()
            except RuntimeError:
                self.worker = None
                self.state = 'unavailable'
                self.next_check = time.monotonic() + 60

    def _check(self, generation, current, pin_map='', elf='', publisher=''):
        def fetch(url, limit, deadline):
            data = self.fetch(url, limit, deadline)
            with self.lock:
                if self.closed.is_set() or generation != self.generation or time.monotonic() >= deadline:
                    raise OSError('Release check stopped or expired.')
            return data

        try:
            result = discover(self.channel, current, self.cache, pin_map=pin_map, current_elf=elf,
                              publisher=publisher, fetch=fetch)
            state = 'ready' if result else 'none'
        except (OSError, ValueError, KeyError, TypeError, RecursionError, ImportError):
            state, result = 'unavailable', None
        with self.lock:
            self.worker = None
            if generation != self.generation:
                return
            self.state, self.download = state, result
            self.failures = min(self.failures + 1, 5) if state == 'unavailable' else 0
            now = time.monotonic()
            self.expires = now + OFFER_SECONDS
            self.next_check = now + (min(60 * 2 ** (self.failures - 1), CHECK_SECONDS)
                                     if self.failures else CHECK_SECONDS)

    def available(self):
        with self.lock:
            if self.state != 'ready' or time.monotonic() >= self.expires:
                return None
            return self.download

    def status(self):
        with self.lock:
            item = self.download if self.state == 'ready' and time.monotonic() < self.expires else None
            return dict(state='waiting' if self.state == 'ready' and item is None else self.state,
                        version=item.release.version if item else None)
