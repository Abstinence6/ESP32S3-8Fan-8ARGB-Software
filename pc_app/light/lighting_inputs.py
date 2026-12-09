"""Own explicitly enabled inputs for one USB or paired LAN session; no PCM on the wire."""
from __future__ import annotations

import math
import time

from ..audio_capture import LoopbackAudioCapture
from ..reactive_argb import MAX_TENTHS, validate_slot
from .transport import RequestError


class LightingInputs:
    # /api and poll run on the same loopback HTTPServer thread.
    def __init__(self, sensors, *, capture=None):
        self._sensors = sensors
        self._capture = LoopbackAudioCapture() if capture is None else capture
        self._session = None
        self._slots = [''] * 8
        self._consent = False
        self._next_sensor_send = 0.0

    def reset(self):
        if self._consent:
            self._capture.stop()
        self._consent = False
        self._session = None
        self._slots = [''] * 8
        self._next_sensor_send = 0.0

    def _stop_capture(self):
        if self._consent:
            self._consent = False
            self._capture.stop()

    def _readings(self):
        rows = {}
        for row in self._sensors():
            value = row['value']
            if type(value) not in (float, int) or not math.isfinite(value) or not 0 <= value <= MAX_TENTHS / 10:
                continue
            try:
                key = validate_slot(row['id'])
            except ValueError:
                continue
            if key:
                rows[key] = row
        return rows

    def capture_profile(self, wire, session, slots):
        """Copy only sources explicitly bound in this live controller session."""
        wire.require_usb_session(session)
        if self._session != session:
            raise RequestError('Прив’яжіть датчики ПК у поточному з’єднанні перед збереженням профілю.', 409)
        readings = self._readings()
        result = [dict(slot=slot, source=self._slots[slot - 1]) for slot in sorted(slots)]
        if any(row['source'] not in readings for row in result):
            raise RequestError('Реактивний профіль потребує доступного датчика ПК для кожного використаного слота.', 409)
        return result

    def prepare_profile(self, wire, session, bindings):
        """Validate sources before any profile writes; do not change host inputs."""
        wire.require_usb_session(session)
        readings = self._readings()
        if any(row['source'] not in readings for row in bindings):
            raise RequestError('Датчик ПК із профілю недоступний. Виберіть доступне джерело і збережіть профіль знову.', 409)
        wire.lighting_inputs(session, 'RFX', authorize=True)
        return dict(session=session, previous_session=self._session, previous_slots=self._slots.copy(),
                    bindings=[dict(row) for row in bindings])

    def commit_profile(self, wire, plan):
        """Restore preferences only after device confirmation; never grant audio."""
        session = plan['session']
        wire.require_usb_session(session)
        if self._session != plan['previous_session'] or self._slots != plan['previous_slots']:
            raise RequestError('Прив’язки датчиків змінилися під час застосування профілю.', 409)
        readings = self._readings()
        if any(row['source'] not in readings for row in plan['bindings']):
            raise RequestError('Датчик ПК став недоступним. Налаштування зон підтверджено, прив’язки не відновлено.', 409)
        if self._session != session:
            self.reset()
            self._session = session
        for row in plan['bindings']:
            self._slots[row['slot'] - 1] = row['source']
        self._next_sensor_send = 0.0

    def apply(self, wire, session, action, value):
        wire.require_usb_session(session)
        if self._session != session:
            self.reset()
            self._session = session
        readings = self._readings()
        if action == 'slot' and isinstance(value, dict) and value.keys() == {'slot', 'source'}:
            slot = value['slot']
            try:
                source = validate_slot(value['source'])
            except ValueError as exc:
                raise RequestError(str(exc)) from exc
            if type(slot) is not int or not 1 <= slot <= 8 or (source and source not in readings):
                raise RequestError('Choose a slot 1–8 and a fresh NWinfo source, or clear the slot.')
            if source:
                wire.lighting_inputs(session, 'RFX', authorize=True)
            self._slots[slot - 1] = source
            self._next_sensor_send = 0.0
        elif action == 'capture' and isinstance(value, dict) and value.keys() == {'consent'} and type(value['consent']) is bool:
            if value['consent'] and not self._consent:
                wire.lighting_inputs(session, 'AUDIO', authorize=True)
                self._capture.start()
                self._consent = True
            elif not value['consent']:
                self._stop_capture()
        elif action != 'status' or value != {}:
            raise RequestError('Unexpected lighting input action or fields.')
        return dict(slots=self._slots.copy(), sensors=list(readings.values()), consent=self._consent,
                    capturing=self._consent and self._capture.running,
                    error=self._capture.error if self._consent else '')

    def poll(self, wire):
        session = self._session
        if session is None:
            return
        try:
            wire.require_usb_session(session)
            now = time.monotonic()
            if any(self._slots) and now >= self._next_sensor_send:
                self._next_sensor_send = now + 1
                readings = self._readings()
                values = tuple((i, round(readings[key]['value'] * 10)) for i, key in enumerate(self._slots, 1)
                               if key in readings)
                if values:
                    wire.lighting_inputs(session, 'RFX', values=values)
            if self._consent:
                if self._capture.error:
                    # Retain the diagnostic for the explicit status action. No retry/capture re-open.
                    return
                levels = self._capture.read_latest()
                if levels is not None:
                    wire.lighting_inputs(session, 'AUDIO', levels=levels)
        except RequestError:
            self.reset()  # Lost transport/maintenance: no feed or consent carries over.
