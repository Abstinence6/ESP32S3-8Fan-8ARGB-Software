"""One-shot firmware maintenance owned by a verified, paired LAN connection."""
from __future__ import annotations

import hashlib
import time

from . import firmware_update as firmware, lighting
from .transport import RequestError, _wire_fields


def target_readback(wire, *, armed=False):
    # A fresh authenticated identity, not the discovery advertisement or cache.
    caps = _wire_fields(wire._record('VERSION?', 'FW VERSION='))
    status = _wire_fields(wire._record('OTA?', 'OTA '))
    return firmware.target_from_version(caps, lambda: status, allow_armed=armed), status


def details(selection, target, status):
    try:
        firmware.ota_endpoint(status, secure=True)
    except firmware.FlashRefused as exc:
        secure_ready, reason = False, str(exc)
    else:
        secure_ready, reason = True, None
    try:
        firmware.ota_endpoint(status)
    except firmware.FlashRefused:
        signed_ready = False
    else:
        signed_ready = True
    return dict(port=selection.ip, variant=target.variant, slot=hex(target.slot), board=target.board,
                version=target.version, release=target.release, ota_ready=signed_ready,
                ota_reason=reason, local_ota_ready=secure_ready, secure_ota_ready=secure_ready,
                usb_ready=False)


def inspect(device, *, release=False):
    owner = device.owner
    owner._firmware_offer = None

    def run(wire):
        try:
            target, status = target_readback(wire)
        except ValueError as exc:
            raise RequestError(str(exc), 409) from exc
        owner._firmware_generation += 1
        offer = str(owner._firmware_generation)
        owner._firmware_offer = (offer, device.session, owner._selection, target, status.get('IP'), time.monotonic() + 180)
        result = dict(offer=offer, **details(owner._selection, target, status))
        return (result, target, status) if release else result
    return device._run(run)


def start(device, offer, image, signature, send, release_publisher):
    owner = device.owner
    confirmation, owner._firmware_offer = owner._firmware_offer, None
    if (confirmation is None or confirmation[:3] != (offer, device.session, owner._selection)
            or time.monotonic() >= confirmation[5]):
        raise RequestError('LAN update selection expired; inspect this controller again.', 409)

    def preflight(wire):
        try:
            target, status = target_readback(wire)
            address, _ = firmware.ota_endpoint(status, secure=signature is None)
            source = firmware.ota_source(address)
        except ValueError as exc:
            raise RequestError(str(exc), 409) from exc
        if (target != confirmation[3] or status.get('IP') != confirmation[4]
                or str(address) != owner._selection.ip
                or target.mac != owner._selection.device_id
                or (image.variant, image.pin_map, image.board) != (target.variant, target.pin_map, target.board)
                or not target.board or image.release <= target.release or image.elf == target.elf
                or str(source) != wire.port.sock.getsockname()[0]):
            raise RequestError('LAN identity, source, connector, pin map, board or newer build changed; no OTA window opened.', 409)
        if release_publisher is not None and (signature is None or status.get('TRUSTED') != '1'
                                               or status.get('PUBLISHER') != release_publisher):
            raise RequestError('The trusted release publisher changed; no OTA window opened.', 409)
        if signature is not None:
            try:
                firmware.verify_publisher(image, signature, status.get('PUBLISHER', ''))
            except (ValueError, ImportError) as exc:
                raise RequestError('The running controller did not verify this publisher signature.', 409) from exc
        return wire, target, address, source

    wire, target, address, source = device._run(preflight)
    device.release_rgb_stream()
    selection = owner._selection
    owner._firmware = dict(active=True, phase='arm', error=None, version=None, release=None,
                           port=selection.ip, method='ota', boot_health=None)
    # The worker receives the only socket reference used for wire operations.
    # Retiring the token before launching also invalidates queued browser writes.
    owner._wire = owner._session = owner._gpio_offer = None
    owner._channels = []
    owner._reconnecting = False
    try:
        owner._firmware_future = owner._executor.submit(
            _run, owner, wire, selection, target, image, address, source, signature, send, release_publisher)
    except RuntimeError as exc:
        wire.close()
        owner._selection = None
        owner._auto_paused = True
        owner._firmware.update(active=False, phase='failed', error='Could not start the LAN update worker.')
        raise RequestError(owner._firmware['error'], 503) from exc


def _run(owner, wire, selection, target, image, address, source, signature, send, publisher):
    error = None
    try:
        if signature is None:
            lighting._send(wire, f'OTA ARMSEC {len(image.data)} {hashlib.sha256(image.data).hexdigest()}', 'OK OTA_SECURE_ARMED')
        else:
            lighting._send(wire, 'OTA ARM', 'OK OTA_ARMED')
        observed, status = target_readback(wire, armed=True)
        armed_address, window = firmware.ota_endpoint(status, armed=True, secure=signature is None)
        if observed != target or armed_address != address or publisher is not None and status.get('PUBLISHER') != publisher:
            raise firmware.FlashRefused('The paired C6 identity or endpoint changed while arming OTA.')
        owner._firmware['phase'] = 'upload'
        # The authenticated socket remains open until upload admission and its
        # exact acknowledgment. There is deliberately no upload retry.
        if signature is None:
            send(address, image, None, window, source=source)
        else:
            send(address, image, signature, window)
    except (RequestError, firmware.FlashRefused):
        error = 'LAN firmware update was not verified; no automatic upload retry was made.'
    except (Exception, SystemExit):
        error = 'LAN firmware upload was not acknowledged; inspect the controller before another attempt.'
    finally:
        if error is not None:
            try:
                lighting._send(wire, 'OTA DISARM', 'OK OTA_DISARMED')
            except (OSError, RequestError):
                pass  # Closing this secure connection also revokes its unused arm.
        wire.close()
    owner._firmware['phase'] = 'reconnect'
    time.sleep(.5)  # The existing firmware acknowledges before its delayed reboot.
    expected_slot = next(slot for slot in firmware.APP_SLOTS if slot != target.slot) if error is None else target.slot
    expected_image = image if error is None else target
    deadline = time.monotonic() + owner._firmware_reconnect_timeout
    delay = .5
    health_error = None
    previous_running = False

    def observe_health(status):
        owner._firmware['boot_health'] = status
        if status['supported']:
            owner._firmware['phase'] = 'boot_check'

    while True:
        candidate = None
        try:
            candidate, verified, channels = owner._open_ready(selection, owner._cancel, True)
            observed, _ = target_readback(candidate)
            previous_running |= bool(error is None and candidate.authenticated
                and (observed.mac, observed.variant, observed.pin_map, observed.board, observed.slot, observed.elf, observed.release)
                == (target.mac, target.variant, target.pin_map, target.board, target.slot, target.elf, target.release))
            if (not candidate.authenticated or (observed.mac, observed.variant, observed.pin_map, observed.board)
                    != (target.mac, target.variant, target.pin_map, target.board)
                    or (observed.slot, observed.elf, observed.release)
                    != (expected_slot, expected_image.elf, expected_image.release)):
                raise ValueError('Reconnected application identity differs.')
            firmware.wait_boot_health(candidate, observed, deadline, observe_health)
            return candidate, verified, channels, observed, error
        except (OSError, ValueError, RequestError) as exc:
            if isinstance(exc, firmware.FlashRefused):
                health_error = str(exc)
            if candidate is not None:
                candidate.close()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            reason = health_error or ('The previous C6 application is running; startup of the new application was not confirmed.'
                if previous_running else 'Could not verify the same C6 and expected build after LAN update.')
            return None, None, [], None, ((error + ' ') if error else '') + reason
        time.sleep(min(delay, remaining))
        delay = min(delay * 2, 5.0)


def finish(owner):
    future, owner._firmware_future = owner._firmware_future, None
    try:
        wire, selection, channels, target, error = future.result()
    except BaseException:
        wire, selection, channels, target, error = None, None, [], None, 'LAN firmware maintenance could not be verified.'
    owner._wire, owner._selection, owner._channels = wire, selection, channels
    owner._presence_policy = owner._host_sent = None
    owner._heartbeat_at = 0.0
    owner._poll_at = time.monotonic() + 4
    if wire is not None:
        from secrets import token_hex
        owner._session = token_hex(16)
    else:
        owner._session = None
        owner._auto_paused = True
    owner._error = error
    owner._firmware.update(active=False, phase='failed' if error else 'complete', error=error,
                            version=target.version if target else None, release=target.release if target else None)
