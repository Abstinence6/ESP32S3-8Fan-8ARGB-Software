"""Light's startup/confirmation workflow; releases cannot authorize an install."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
import re
import secrets
import sys
from threading import Lock, Thread
import time
from urllib.request import ProxyHandler, build_opener

from .. import windows_updater
from . import firmware_update as firmware, release_updates as releases
from .transport import RequestError

IDENTITY = Path(__file__).with_name('light-build.json')


def installed_version():
    if not windows_updater.supported():
        return None
    try:
        version, commit = releases.parse_windows_identity(releases.read_asset(IDENTITY, 1024))
        data = releases.read_asset(Path(sys.executable), releases.WINDOWS.limit)
        releases.verify_windows_identity(data, releases.Release(version, commit, len(data), ''))
        return version
    except (OSError, ValueError, RecursionError):
        return None


@dataclass(frozen=True)
class FirmwareOffer:
    token: str
    serial_offer: str
    download: releases.Download
    publisher: str
    method: str
    poll: releases.ReleasePoll
    connection: tuple | None = None


def publisher_for(target, status):
    key = status.get('PUBLISHER', '')
    if (target.board != releases.BOARD or status.get('TRUSTED') != '1'
            or not re.fullmatch(r'04[0-9a-f]{128}', key)):
        return None
    return key


class Updates:
    def __init__(self, cache=None, *, fetch=releases.fetch_github, current=installed_version,
                 prepare=windows_updater.prepare_staged, launch=windows_updater.launch_helper, restart_args=()):
        cache = releases.cache_path() if cache is None else cache
        self.windows = releases.ReleasePoll(releases.WINDOWS, cache, fetch)
        self.channels = {name: releases.ReleasePoll(channel, cache, fetch) for name, channel in releases.FIRMWARE.items()}
        self.current = current()
        self.prepare, self.launch, self.restart_args = prepare, launch, restart_args
        self.firmware = None
        self.offer = None
        self.probe_target = None
        self.probe_at = 0.
        self.reason = 'waiting'
        self.ota_ready = False
        self.restart = 'idle'
        self.restart_error = None
        self.staged = None
        self.stage_lock = Lock()
        self.closed = False

    def service(self, server):
        self.windows.poll((self.current,) if self.current else None)
        if self.restart == 'staged':
            assert self.staged is not None
            stage, target, digest, item = self.staged
            self.staged = None
            try:
                if self.windows.available() != item:
                    raise ValueError('Verified Windows release changed during preparation.')
                self.launch(stage, target, digest, restart_args=self.restart_args)
            except (OSError, ValueError):
                windows_updater.cleanup_stage(stage, target)
                self.restart_error = 'Не вдалося запустити помічник; чинний EXE не змінено.'
                self.restart = 'failed'
            else:
                self.restart = 'restarting'
                Thread(target=server.shutdown, name='light-update-shutdown', daemon=True).start()

    def _select(self, target, status):
        key = publisher_for(target, status)
        variant = target.variant if target.board == releases.BOARD else None
        self.firmware = self.channels.get(variant) if variant else None
        for name, poll in self.channels.items():
            poll.poll((str(target.release), target.pin_map.hex(), target.elf, key or '') if name == variant else None)
        self.reason = 'untrusted' if target.board == releases.BOARD else 'unsupported'
        try:
            secure = status.get('SECURE') == '1'
            firmware.ota_endpoint(status, local=(not key and not secure and target.variant == 'native_usb'), secure=not key and secure)
        except firmware.FlashRefused:
            self.ota_ready = False
        else:
            self.ota_ready = bool(key) or target.variant == 'native_usb' or secure

    def _clear(self, reason):
        self.firmware, self.reason, self.ota_ready, self.offer = None, reason, False, None
        for poll in self.channels.values():
            poll.poll(None)

    def observe(self, controller):
        mark = controller.firmware_release_connection()
        now = time.monotonic()
        if mark != self.probe_target:
            self.probe_target, self.probe_at = mark, 0.
            self._clear('waiting')
        if not mark or now < self.probe_at or self.restart_busy():
            return
        self.probe_at = now + 30
        try:
            target, status = controller.firmware_release_target()
        except RequestError:
            self._clear('unsupported')
        else:
            self._select(target, status)

    def snapshot(self):
        windows = self.windows.status() if self.current else dict(state='unsupported', version=None)
        item = self.windows.available()
        firmware_status = self.firmware.status() if self.firmware else dict(state=self.reason, version=None)
        return dict(windows=dict(windows, current=self.current, digest=item.release.digest if item else None,
                                 restart=self.restart, error=self.restart_error),
                    firmware=dict(firmware_status, ota_ready=self.ota_ready))

    def check_now(self, component):
        if component not in ('windows', 'firmware') or self.restart_busy():
            raise RequestError('Select Windows or firmware when no restart is active.', 409)
        poll = self.windows if component == 'windows' else self.firmware
        if poll is None or not poll.request_check():
            raise RequestError('Release check unavailable or already running; connect a compatible controller for firmware.', 409)
        poll.poll(poll.target)

    def inspect(self, controller, method):
        self.offer = None
        if method not in ('usb', 'ota') or self.restart_busy():
            raise RequestError('Select an available USB or LAN update.', 409)
        if method == 'usb' and getattr(controller, 'is_lan', False):
            raise RequestError('USB ROM flashing requires the physical USB connection.', 409)
        details, target, status = controller.inspect_firmware(release=True)
        self._select(target, status)
        key = publisher_for(target, status)
        poll = self.firmware
        item = poll.available() if poll else None
        unsigned = bool(item and not item.release.signature)
        if (not poll or not item or (not unsigned and not key)
                or (method == 'ota' and not (details['ota_ready'] or (unsigned and details.get('local_ota_ready'))))):
            raise RequestError('No freshly verified, newer release matches this C6, its publisher and update method.', 409)
        if unsigned and method == 'ota' and target.variant != 'native_usb' and not details.get('secure_ota_ready'):
            raise RequestError('Unsigned LAN OTA requires native USB authorization.', 409)
        token = secrets.token_hex(16)
        self.offer = FirmwareOffer(token, details['offer'], item, '' if unsigned else key, method, poll,
                                   controller.firmware_release_connection())
        return dict(details, token=token, candidate=item.release.version, board=target.board, signed=not unsigned)

    def apply(self, server, token):
        offer, self.offer = self.offer, None
        controller = server.device_controller()
        if (not isinstance(token, str) or not offer or token != offer.token or self.restart_busy()
                or offer.poll.available() != offer.download or controller.firmware_release_connection() != offer.connection):
            raise RequestError('Release selection expired; inspect the connected C6 again.', 409)
        item = offer.download
        try:
            data = releases.read_asset(item.path, offer.poll.channel.limit)
            image = releases.verify(offer.poll.channel, item.release, data, offer.publisher)
        except (OSError, ValueError, ImportError) as exc:
            raise RequestError('Cached C6 release failed re-verification; no write started.', 409) from exc
        assert image is not None
        if offer.method == 'ota':
            controller.start_ota_update(offer.serial_offer, image, item.release.signature or None,
                                               send=server.ota_send, release_publisher=offer.publisher or None)
        else:
            controller.start_firmware_update(offer.serial_offer, image, flash=server.usb_flash,
                                                    release_publisher=offer.publisher or None)
        server.pause_rgb_for_update()

    def restart_busy(self):
        return self.restart in ('preparing', 'staged', 'restarting')

    def install(self, controller, version, digest):
        item = self.windows.available()
        if (not self.current or item is None or (version, digest) != (item.release.version, item.release.digest)
                or self.restart_busy() or controller.firmware_active()):
            raise RequestError('This verified Windows update is no longer available, or firmware maintenance is active.', 409)
        self.restart, self.restart_error = 'preparing', None
        try:
            Thread(target=self._prepare_windows, args=(item,), name='light-update-prepare', daemon=True).start()
        except RuntimeError as exc:
            self.restart = 'failed'
            raise RequestError('Could not start the Windows update worker.', 503) from exc

    def _prepare_windows(self, item):
        target = Path(sys.executable).resolve()

        def copy(path):
            data = releases.read_asset(item.path, releases.WINDOWS.limit)
            releases.verify(releases.WINDOWS, item.release, data)
            path.write_bytes(data)
            return item.release.digest

        try:
            stage, digest = self.prepare(target, copy)
        except (ValueError, OSError):
            self.restart_error = 'Не вдалося перевірити або підготувати EXE; чинний файл не змінено.'
            self.restart = 'failed'
            return
        with self.stage_lock:
            if not self.closed:
                self.staged = (stage, target, digest, item)
                self.restart = 'staged'
                return
        windows_updater.cleanup_stage(stage, target)

    def close(self):
        with self.stage_lock:
            self.closed = True
            staged, self.staged = self.staged, None
        for poll in (self.windows, *self.channels.values()):
            poll.closed.set()
        if staged:
            stage, target, _, _ = staged
            windows_updater.cleanup_stage(stage, target)


def prove_startup(origin, stage, token, expected, shutdown):
    """A replacement must actually serve its own bundled browser UI before acknowledgment."""
    client = build_opener(ProxyHandler({}))
    path = '/'
    try:
        for path, content in expected.items():
            with client.open(origin + path, timeout=3) as response:
                if response.status != 200 or sha256(response.read(len(content) + 1)).digest() != sha256(content).digest():
                    raise ValueError('Replacement did not serve its exact bundled browser assets.')
        path = '/api/state'
        with client.open(origin + path, timeout=3) as response:
            state = json.loads(response.read(1024 * 1024))
        if [row['channel'] for row in state['channels']] != list(range(1, 9)):
            raise ValueError('Replacement did not serve its channel API.')
        path = 'startup receipt'
        windows_updater.acknowledge_startup(stage, Path(sys.executable).resolve(), token)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, RecursionError) as exc:
        windows_updater.record_startup_error(stage, Path(sys.executable).resolve(),
                                             f'Loopback verification {path}: {type(exc).__name__}: {exc}')
        shutdown()
        return False
    return True


def finish_startup(stage, target, token, *, pause=time.sleep):
    """Wait for the helper's receipt before deleting the previous EXE."""
    for _ in range(75):
        if windows_updater.startup_confirmed(stage, token) and windows_updater.cleanup_stage(stage, target):
            return True
        pause(1)
    return False
