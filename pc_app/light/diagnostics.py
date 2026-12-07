"""Allowlisted Light support evidence; never collect raw wire or exception text."""
from collections import deque
from datetime import datetime, timezone
from io import BytesIO
import json
from zipfile import ZIP_DEFLATED, ZipFile


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


class Diagnostics:
    """Process-local, in sequence order; caller holds the USB owner's lock."""

    def __init__(self):
        self.journal = deque(maxlen=64)
        self.lighting = None

    def record(self, event):
        # Call sites supply only application-defined event codes.
        sequence = self.journal[-1]['sequence'] + 1 if self.journal else 1
        self.journal.append(dict(sequence=sequence, observed_utc=utc_now(), event=event))

    def observe_lighting(self, session, version, status_led, pincfg, argb):
        # Store only the parsed, typed sections, never the original record.
        self.lighting = (session, utc_now(), dict(version=version, status_led=status_led, pincfg=pincfg, argb=argb))
        self.record('lighting_readback')

    def report(self, session):
        lighting = None
        if self.lighting is not None:
            observed_session, observed_utc, readback = self.lighting
            lighting = dict(observed_utc=observed_utc, same_usb_session=observed_session == session, readback=readback)
        return dict(schema=1, generated_utc=utc_now(), usb_connected=session is not None,
                    lighting=lighting, journal=list(self.journal))


def support_zip(report):
    stream = BytesIO()
    with ZipFile(stream, 'w', compression=ZIP_DEFLATED) as output:
        output.writestr('diagnostics.json', json.dumps(report, indent=2, allow_nan=False) + '\n')
        output.writestr('README.txt', 'FanARGB Light diagnostic snapshot.\n'
                        'Readback is last observed, not guaranteed live. Check its UTC timestamp.\n'
                        'No raw logs, USB identifiers, session tokens, network settings or credentials.\n')
    return stream.getvalue()