"""PC-local preference and strict USB identity, never a remembered COM name."""
from dataclasses import dataclass
from errno import EACCES, EAGAIN, EBUSY
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from ..serial_owner import SerialPortLeasedError, SerialPortUnownedError, SerialProxyClient

USB_SERIAL = re.compile(r'[A-Za-z0-9_.:-]{1,256}')
WINDOWS_COM = re.compile(r'COM[1-9][0-9]{0,4}', re.IGNORECASE)
WIN_OPEN_DENIED = re.compile(r"could not open port '[^']+': PermissionError\(13,")


class UsbBusy(OSError):
    """Opening did not succeed; no protocol bytes were sent."""


def busy_open_error(error):
    # pyserial 3.5's Win32 open failure puts WinError's repr in a single
    # argument, unlike its POSIX implementation which preserves errno.
    return (isinstance(error, UsbBusy) or error.errno in (EACCES, EAGAIN, EBUSY)
            or WIN_OPEN_DENIED.match(str(error)) is not None)


def check_direct_usb(port, *, identified):
    if WINDOWS_COM.fullmatch(port) is None:
        return
    try:
        agent = SerialProxyClient(port)
    except ConnectionRefusedError:
        return  # No listener; an explicit unmatched manual selection also uses this path.
    except SerialPortUnownedError:
        if identified:
            return
        raise OSError('Cannot verify USB identity for direct COM fallback.') from None
    except SerialPortLeasedError as exc:
        if exc.__cause__ is None:
            raise UsbBusy('COM is leased for a firmware update.') from None
        raise OSError('The background agent did not confirm access to COM.') from None
    except OSError:
        raise OSError('The background agent did not confirm access to COM.') from None
    # Light never shares the full app's untagged fan/lighting data stream.
    agent.close()
    raise UsbBusy('COM is owned by the background agent.')


@dataclass(frozen=True)
class UsbIdentity:
    vid: int
    pid: int
    serial_number: str

    @classmethod
    def from_record(cls, record):
        if not isinstance(record, dict):
            return None
        vid, pid, serial = (record.get(key) for key in ('vid', 'pid', 'serial_number'))
        if (type(vid) is not int or not 0 < vid <= 0xffff or type(pid) is not int or not 0 < pid <= 0xffff
                or type(serial) is not str or USB_SERIAL.fullmatch(serial) is None):
            # pyserial on Windows can return a location-derived instance ID (with '&').
            return None
        return cls(vid, pid, serial)

    def matching_ports(self, ports):
        return [item['device'] for item in ports if self == self.from_record(item)]

    def resolves(self, ports, port):
        return (self.matching_ports(ports) == [port]
                and sum(item['device'] == port for item in ports) == 1)


def automatic_usb_candidates(ports):
    """Native Espressif USB only; generic UART bridges need an explicit first choice."""
    candidates = []
    for item in ports:
        identity = UsbIdentity.from_record(item)
        if (identity is not None and (identity.vid, identity.pid) == (0x303A, 0x1001)
                and identity.resolves(ports, item['device'])):
            candidates.append((item['device'], identity))
    return candidates


def settings_path():
    if os.name == 'nt':
        root = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    else:
        root = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    return root / 'FanARGBLight' / 'usb-connection.json'


def load_settings(path):
    if path is None:
        return True, None
    try:
        with path.open('rb') as source:
            data = json.loads(source.read(2049))
            if source.tell() > 2048 or type(data) is not dict or type(data.get('enabled')) is not bool:
                return False, None
        return data['enabled'], UsbIdentity.from_record(data.get('usb'))
    except FileNotFoundError:
        return True, None
    except (OSError, ValueError, RecursionError):
        return False, None


def save_settings(path, enabled, identity):
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {'enabled': enabled, 'usb': vars(identity) if identity else None}
    temp = NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False)
    temporary = Path(temp.name)
    try:
        with temp:
            json.dump(payload, temp)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
