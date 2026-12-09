"""One Light host RGB source at a time; the HTTP owner drives USB or paired LAN."""
from __future__ import annotations

from dataclasses import dataclass
import time

from ..argb_effects import MODES, render_effect
from ..openrgb_native import OpenRGBNativeServer
from .openrgb import OpenRgbBridge, RGB_POLL_SECONDS
from .transport import RequestError


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


@dataclass(frozen=True)
class Studio:
    targets: tuple[int, ...] | None  # None = all nonzero USB outputs.
    mode: str
    primary: tuple[int, int, int]
    secondary: tuple[int, int, int]
    brightness: int
    speed: int

    @classmethod
    def parse(cls, config):
        if config.keys() != {'channel', 'mode', 'colors', 'brightness', 'speed'}:
            raise RequestError('Supply the Studio target, pattern, colors, brightness and speed.')
        channel, mode, colors, brightness, speed = (config[key] for key in
                                                     ('channel', 'mode', 'colors', 'brightness', 'speed'))
        targets = [channel] if _integer(channel, 1, 8) else channel
        valid_targets = (isinstance(targets, list) and 1 <= len(targets) <= 8 and
                         all(_integer(ch, 1, 8) for ch in targets) and len(set(targets)) == len(targets))
        if ((channel != 'all' and not valid_targets) or mode not in MODES or
                not _integer(brightness, 0, 255) or not _integer(speed, 10, 250) or
                not isinstance(colors, list) or len(colors) != 2 or
                any(not isinstance(color, list) or len(color) != 3 or
                    any(not _integer(n, 0, 255) for n in color) for color in colors)):
            raise RequestError('Invalid Studio target or effect settings.')
        return cls(None if channel == 'all' else tuple(targets), mode,
                   (colors[0][0], colors[0][1], colors[0][2]), (colors[1][0], colors[1][1], colors[1][2]),
                   brightness, speed)

    def channels(self, counts):
        return tuple(ch for ch, n in enumerate(counts, 1) if n and (self.targets is None or ch in self.targets))

    def frames(self, counts, seconds):
        return {ch: render_effect(self.mode, counts[ch - 1], seconds, self.primary, self.secondary,
                                  self.brightness, self.speed / 50)
                for ch in self.channels(counts)}


class RgbOwner:
    def __init__(self, bridge, native_port, *, e131_port=None):
        self.bridge = bridge
        self.native_port = native_port
        self.e131_port = bridge.address[1] if bridge is not None else e131_port
        self.owner = 'e131' if bridge else None  # Preserve --openrgb's opt-in behavior.
        self.sdk = None
        self.game = None
        self._controller = None
        self._bridge_session = None
        self.studio = None
        self.session = None
        self.counts = ()
        self.error = None
        self.started = self.next_tick = 0.0

    def snapshot(self, session):
        active = bool(session) and (self.owner == 'e131' or session == self.session)
        owner = self.owner if active else None
        return dict(owner=owner, error=self.error, sdk_allowed=self.native_port is not None,
                    e131_allowed=self.e131_port is not None,
                    sdk_address=self.sdk.address if owner == 'sdk' and self.sdk else None,
                    e131_address=self.bridge.address if self.bridge else None,
                    channels=(list(self.studio.channels(self.counts)) if owner == 'studio' and self.studio else
                              list(self.game.snapshot()['channels']) if owner == 'game' and self.game else []))

    def stop(self, *, keep_e131=False, error=None):
        if self.game is not None:
            self.game.stop()
        controller, self._controller = self._controller, None
        if controller is not None and hasattr(controller, 'release_rgb_stream'):
            try:
                controller.release_rgb_stream()
            except RequestError as exc:
                error = error or str(exc)
        self.owner = 'e131' if keep_e131 and self.owner == 'e131' else None
        self._bridge_session = None
        self.session, self.studio, self.counts, self.error = None, None, (), error
        if self.sdk:
            self.sdk.stop()
            self.sdk = None
        self._drain_udp()

    def _drain_udp(self):
        if self.bridge:
            try:
                self.bridge.reset()
            except OSError:
                self.bridge.close()
                self.bridge = None
                if self.owner == 'e131':
                    self.owner = None
                self.error = 'Local OpenRGB E1.31 listener stopped.'

    @staticmethod
    def validate_game(channels, brightness):
        if (not isinstance(channels, list) or not 1 <= len(channels) <= 8
                or any(not _integer(ch, 1, 8) for ch in channels)
                or len(set(channels)) != len(channels) or not _integer(brightness, 0, 255)):
            raise RequestError('Choose distinct available game channels and brightness from 0 to 255.')

    def start_game(self, controller, channels, brightness, *, game='cs2', port=None):
        self.validate_game(channels, brightness)
        if self.game is None:
            raise RequestError('Game integration is unavailable.', 409)
        try:
            self.game.validate_selection(game, port)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        session, counts = controller.usb_rgb_layout()
        if any(not counts[ch - 1] for ch in channels):
            raise RequestError('Configure LEDs on every selected game channel first.', 409)
        self.stop()
        try:
            self.game.configure(True, channels, brightness, game=game, port=port)
        except ValueError as exc:
            raise RequestError('Invalid game lighting settings.') from exc
        except OSError as exc:
            raise RequestError('Could not open the local game event receiver.', 409) from exc
        self.owner, self.session, self.counts, self._controller = 'game', session, counts, controller
        self.started = self.next_tick = time.monotonic()
        return self.snapshot(session)

    def select(self, controller, action, source, config):
        if (action not in ('start', 'stop') or not isinstance(config, dict) or
                not (source in ('sdk', 'e131', 'studio') or (action == 'stop' and source is None)) or
                (config and not (action == 'start' and source == 'studio'))):
            raise RequestError('Unexpected RGB source, action or settings.')
        if action == 'stop':
            if source is None or source == self.owner:
                self.stop()
            return self.snapshot(controller.usb_rgb_session())
        if source == 'sdk' and self.native_port is None:
            raise RequestError('Дозвольте OpenRGB SDK у налаштуваннях OpenRGB / мережа.', 409)
        if source == 'e131' and self.e131_port is None:
            raise RequestError('Дозвольте E1.31 у налаштуваннях OpenRGB / мережа.', 409)
        studio = Studio.parse(config) if source == 'studio' else None
        session, counts = controller.usb_rgb_layout()
        if not any(counts) or (studio and studio.targets and any(not counts[ch - 1] for ch in studio.targets)):
            raise RequestError('No LEDs configured for this RGB target.', 409)
        if source == 'e131' and self.bridge is None:
            try:
                self.bridge = OpenRgbBridge(self.e131_port)
            except OSError as exc:
                raise RequestError(f'Не вдалося відкрити E1.31 на 127.0.0.1:{self.e131_port}/UDP.', 409) from exc
        self.stop()
        if source == 'sdk':
            assert self.native_port is not None
            sdk = OpenRGBNativeServer(port=self.native_port, name='FanARGB Light',
                                      serial='FanARGB-Light', location=('LAN' if getattr(controller, 'is_lan', False) else 'USB') + ' via FanARGB Light')
            try:
                sdk.start(counts)
            except OSError as exc:
                raise RequestError(f'Could not bind OpenRGB SDK 127.0.0.1:{self.native_port}/TCP.', 409) from exc
            self.sdk = sdk
        self.owner, self.session, self.counts, self.studio = source, session, counts, studio
        self._controller = controller
        self.started = self.next_tick = time.monotonic()
        return self.snapshot(session)

    def poll(self, controller):
        now = time.monotonic()
        if now < self.next_tick:
            return
        self.next_tick = now + RGB_POLL_SECONDS
        session = controller.usb_rgb_session()
        if self.owner in ('sdk', 'studio', 'game') and session != self.session:
            self.stop(error='Controller connection changed; restart the RGB source.')
        if self.owner == 'e131' and session and self.bridge:
            if self._bridge_session is not None and session != self._bridge_session:
                self._drain_udp()
            self._bridge_session = session
            self._controller = controller
            try:
                self.bridge.poll(controller)
            except OSError:
                self.bridge.close()
                self.bridge = None
                self.stop(error='Local OpenRGB E1.31 listener stopped.')
            return
        self._drain_udp()
        frames = (self.sdk.read_latest() if self.sdk else
                  self.studio.frames(self.counts, now - self.started) if self.studio else
                  self.game.frames(self.counts, now) if self.owner == 'game' and self.game else {})
        if frames:
            try:
                controller.stream_rgb(frames, session=self.session, layout=self.counts)
            except RequestError as exc:
                self.stop(error=str(exc))
