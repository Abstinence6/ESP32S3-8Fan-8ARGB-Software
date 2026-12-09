"""Inspect Light's actual one-file bundle and optionally exercise it on Windows."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import zlib
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
from zipfile import ZipFile

from . import release_updates as releases
from .. import windows_updater

EXE = "FanARGBLight.exe"
ZIP = "FanARGBLight-Windows.zip"
IPC_MODULES = {"pc_app.autostart", "pc_app.monitor", "pc_app.nwinfo_sensors", "pc_app.sensor_helper"}
LIGHT_PROTOCOL_MODULES = {f"pc_app.{name}" for name in (
    "argb_effects", "audio_capture", "case_artwork", "case_geometry", "case_layout", "native_effects_protocol",
    "openrgb_native", "reactive_argb", "sacn_bridge", "serial_owner", "windows_updater",
    "lan_control", "lan_discovery", "lan_endpoint", "network_diagnostics",
)}
LIGHT_MODULES = {"pc_app", "pc_app.light"} | {
    f"pc_app.light.{name}" for name in (
        "__main__", "sensors", "server", "transport", "connection", "layout", "lighting", "openrgb", "firmware_update",
        "network", "gpio", "pc_state", "profiles", "release_updates", "rgb", "diagnostics", "lighting_effects", "lighting_inputs", "update_flow", "tray", "windows_host", "history", "lan",
        "games", "game_protocols", "profile_extensions", "rgb_settings", "icons", "windows_power", "spatial3d", "lan_device", "lan_security", "lan_update", "presence",
    )
}
REQUIRED_MODULES = IPC_MODULES | LIGHT_MODULES | LIGHT_PROTOCOL_MODULES | {
    "serial", "serial.tools.list_ports_windows", "psutil", "esptool", "esptool.cmds", "esptool.targets.esp32c6",
    "cryptography.hazmat.primitives.asymmetric.ec", "pefile", "soundcard", "soundcard.mediafoundation", "zeroconf", "ifaddr",
    "cryptography.hazmat.primitives.ciphers.aead", "cryptography.hazmat.primitives.kdf.hkdf",
}
ASSETS = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"),
          "/case-3d.css": ("case-3d.css", "text/css"),
          "/case-3d.js": ("case-3d.js", "text/javascript"),
          "/games.js": ("games.js", "text/javascript"),
          "/presence.js": ("presence.js", "text/javascript"),
          "/spatial3d.js": ("spatial3d.js", "text/javascript"),
          "/fanargb-light.png": ("fanargb-light.png", "image/png"),
          "/favicon.ico": ("favicon.ico", "image/x-icon")}
REQUIRED_FILES = {f"pc_app/light/static/{name}" for name, _ in ASSETS.values()} | {
    "esptool/targets/stub_flasher/1/esp32c6.json", "pc_app/light/light-build.json",
    "soundcard/mediafoundation.py.h",
}
QT_MODULES = {"QtCore", "QtNetwork", "QtGui", "QtWidgets"}
REQUIRED_NATIVE = {f'{name.lower()}.pyd' for name in QT_MODULES} | {
    f'qt6{name[2:].lower()}.dll' for name in QT_MODULES}

ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def _png_dimensions(data):
    if not isinstance(data, bytes) or not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('Expected a PNG icon image.')
    position, dimensions, ended = 8, None, False
    while position + 12 <= len(data):
        size = struct.unpack_from('>I', data, position)[0]
        kind = data[position + 4:position + 8]
        end = position + size + 12
        if end > len(data) or zlib.crc32(data[position + 4:end - 4]) != struct.unpack_from('>I', data, end - 4)[0]:
            raise ValueError('Invalid PNG icon chunk.')
        if position == 8:
            if kind != b'IHDR' or size != 13:
                raise ValueError('Invalid PNG icon header.')
            width, height, depth, color, compression, filtering, interlace = struct.unpack_from('>IIBBBBB', data, position + 8)
            if not width or width != height or (depth, color, compression, filtering, interlace) != (8, 6, 0, 0, 0):
                raise ValueError('Expected a square 8-bit RGBA icon PNG.')
            dimensions = width, height
        if kind == b'IEND':
            if size != 0 or end != len(data):
                raise ValueError('Invalid PNG icon ending.')
            ended = True
            break
        position = end
    if not ended or dimensions is None:
        raise ValueError('Incomplete PNG icon.')
    return dimensions


def verify_icon_assets(png, ico):
    if _png_dimensions(png) != (256, 256):
        raise ValueError('Application PNG must be 256 by 256.')
    if len(ico) < 6 or struct.unpack_from('<HHH', ico) != (0, 1, len(ICON_SIZES)):
        raise ValueError('Expected all nine application icon sizes.')
    images, end = {}, 6 + 16 * len(ICON_SIZES)
    for index, expected in enumerate(ICON_SIZES):
        width, height, colors, reserved, planes, bits, length, offset = struct.unpack_from('<BBBBHHII', ico, 6 + 16 * index)
        width, height = width or 256, height or 256
        if (width, height, colors, reserved, planes, bits) != (expected, expected, 0, 0, 0, 32):
            raise ValueError('Invalid ICO directory entry.')
        if offset != end or length < 20 or offset + length > len(ico):
            raise ValueError('Invalid or overlapping ICO payload.')
        image = ico[offset:offset + length]
        if _png_dimensions(image) != (expected, expected):
            raise ValueError('ICO payload dimensions do not match the directory.')
        images[expected] = image
        end += length
    if end != len(ico):
        raise ValueError('Unexpected trailing ICO payload.')
    return images


def verify_pe_icon(executable, ico):
    import pefile

    # The executable's native icon must contain the exact bundled ICO images.
    images = verify_icon_assets(ico[struct.unpack_from('<I', ico, 6 + 16 * 8 + 12)[0]:], ico)
    pe = pefile.PE(str(executable), fast_load=True)
    try:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']])
        types = {entry.id: entry for entry in pe.DIRECTORY_ENTRY_RESOURCE.entries if entry.id is not None}
        icon_data = {}
        for entry in types[3].directory.entries:
            values = []
            for language in entry.directory.entries:
                resource = language.data.struct
                values.append(pe.get_data(resource.OffsetToData, resource.Size))
            if not values or any(value != values[0] for value in values):
                raise ValueError('Inconsistent native icon resources.')
            icon_data[entry.id] = values[0]
        groups = types[14].directory.entries
        if not groups:
            raise ValueError('Missing native application icon group.')
        group = min((entry for entry in groups if entry.id is not None), key=lambda entry: entry.id)
        resource = group.directory.entries[0].data.struct
        data = pe.get_data(resource.OffsetToData, resource.Size)
        if len(data) != 6 + 14 * len(ICON_SIZES) or struct.unpack_from('<HHH', data) != (0, 1, len(ICON_SIZES)):
            raise ValueError('Invalid native application icon group.')
        for index, size in enumerate(ICON_SIZES):
            width, height, colors, reserved, planes, bits, length, resource_id = struct.unpack_from('<BBBBHHIH', data, 6 + 14 * index)
            if ((width or 256, height or 256, colors, reserved, planes, bits) != (size, size, 0, 0, 0, 32)
                    or length != len(images[size]) or icon_data.get(resource_id) != images[size]):
                raise ValueError('Native application icon differs from the bundled fan icon.')
    except (AttributeError, KeyError, IndexError, StopIteration, struct.error) as exc:
        raise ValueError('Missing native application icon resources.') from exc
    finally:
        pe.close()


def verify_contents(modules: set[str], entries: dict[str, str]) -> None:
    paths = {name.replace("\\", "/").lower() for name in entries}
    helper = {name for name in paths if name.startswith('sensorhelper/')}
    names = paths - helper
    basenames = {name.rsplit("/", 1)[-1] for name in names}
    missing = (REQUIRED_MODULES - modules) | (REQUIRED_FILES - names) | (REQUIRED_NATIVE - basenames)
    nwinfo = {name for name in names if name.startswith("nwinfo/") and name.endswith("/nwinfo.exe")}
    if len(nwinfo) != 1:
        missing.add("exactly one nwinfo/**/nwinfo.exe")
    if 'qwindows.dll' not in basenames:
        missing.add('qwindows.dll')
    if 'sensorhelper/sensorhelper.exe' not in helper or not {
        'nwinfo.exe', 'qtnetwork.pyd', 'qt6network.dll'
    } <= {name.rsplit('/', 1)[-1] for name in helper if name.startswith('sensorhelper/_internal/')}:
        missing.add('SensorHelper onedir payload')
    if missing:
        raise ValueError(f"Missing Light bundle entries: {', '.join(sorted(missing))}")

    local = {path.stem for path in Path(__file__).resolve().parents[1].glob("*.py")}
    allowed = LIGHT_MODULES | IPC_MODULES | LIGHT_PROTOCOL_MODULES
    unexpected = {
        name for name in modules
        if (name.startswith("pc_app.") and name not in allowed)
        or name.split(".")[0] in local
        or name.split(".")[0] in {"PyQt5", "PyQt6", "pyqtgraph"}
        or (name.startswith("PySide6.Qt") and name.removeprefix('PySide6.') not in QT_MODULES)
    }
    scripts = {name for name, kind in entries.items()
               if kind == "s" and name != "pyiboot01_bootstrap" and not name.startswith("pyi_rth_")}
    if scripts != {"light_entry"}:
        raise ValueError(f"Expected only light_entry as the application entry, found {sorted(scripts)}")
    unexpected.update(name for name in names if (
        name.rsplit("/", 1)[-1] in {"sensorhelper.exe", "gnwinfo.exe", "gnwinfox86.exe", "nwinfox86.exe"}
        or (name.startswith("pc_app/light/static/demo-") and name.endswith(".js"))
        or (name.rsplit("/", 1)[-1].startswith("qt6") and name.endswith(".dll")
            and name.rsplit("/", 1)[-1] not in REQUIRED_NATIVE | {'qt6svg.dll'})
        or (name.startswith("pyside6/qt") and name.endswith(".pyd")
            and name.rsplit("/", 1)[-1] not in REQUIRED_NATIVE)
    ))
    if unexpected:
        raise ValueError(f"Non-Light payload present: {', '.join(sorted(unexpected))}")


def verify_archive(executable: Path, archive: Path) -> None:
    if (executable.name, archive.name) != (EXE, ZIP):
        raise ValueError(f"Expected {EXE} and {ZIP}")
    with ZipFile(archive) as bundle:
        if bundle.namelist() != [EXE]:
            raise ValueError(f"{ZIP} must contain only {EXE} at its root")
        with bundle.open(EXE) as archived, executable.open("rb") as original:
            for chunk in iter(lambda: original.read(2**20), b""):
                if archived.read(len(chunk)) != chunk:
                    raise ValueError("Archived Windows executable differs from the inspected executable")
            if archived.read(1):
                raise ValueError("Archived Windows executable is larger than the inspected executable")


def inspect_executable(executable: Path, data: bytes, *, development=False):
    from PyInstaller.archive.readers import CArchiveReader  # pyright: ignore[reportMissingImports]

    archive = CArchiveReader(str(executable))
    modules = set(archive.open_embedded_archive('PYZ.pyz').toc)
    verify_contents(modules, {name: entry[-1] for name, entry in archive.toc.items()})
    assets = {name.replace('\\', '/'): name for name in archive.toc}
    png = archive.extract(assets['pc_app/light/static/fanargb-light.png'])
    ico = archive.extract(assets['pc_app/light/static/favicon.ico'])
    verify_icon_assets(png, ico)
    verify_pe_icon(executable, ico)
    [key] = [name for name in archive.toc if name.replace('\\', '/') == 'pc_app/light/light-build.json']
    version, commit = releases.parse_windows_identity(archive.extract(key), development=development)
    release = releases.Release(version, commit, len(data), sha256(data).hexdigest())
    releases.verify_windows_identity(data, release)
    return release


def _smoke_origin() -> str:
    host, port = "127.0.0.1", 42388
    with socket.socket() as probe:
        if probe.connect_ex((host, port)) == 0:
            raise ValueError(f"Port {port} is already in use; cannot verify that responses come from this EXE")
    return f"http://{host}:{port}"


def _stop(process):
    if process.poll() is None:
        import psutil

        image = Path(process.args[0]).resolve()
        children = []
        try:
            for child in psutil.Process(process.pid).children():
                try:
                    if Path(child.exe()).resolve() == image:
                        child.terminate()
                        children.append(child)
                except psutil.NoSuchProcess:
                    continue
        except psutil.NoSuchProcess:
            pass
        _, live = psutil.wait_procs(children, timeout=10)
        if live:
            raise TimeoutError('Packaged Light still has a running one-file child.')
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()  # This Popen still owns the original Windows process handle.
            process.wait(timeout=10)


def smoke(executable: Path) -> None:
    origin = _smoke_origin()
    client = build_opener(ProxyHandler({}))
    with tempfile.TemporaryDirectory(prefix="light-smoke-") as profile, tempfile.TemporaryFile() as log:
        # Never activate a remembered device from the operator's Windows profile.
        env = {**os.environ, "LOCALAPPDATA": profile}
        process = subprocess.Popen([str(executable.resolve()), windows_updater.SKIP_FLAG, "--no-browser"],
                                   stdout=log, stderr=log, env=env)
        try:
            deadline = time.monotonic() + 60
            while process.poll() is None:
                try:
                    with client.open(origin + "/", timeout=2) as response:
                        if response.headers.get_content_type() != "text/html" or not response.read():
                            raise ValueError("Unexpected response from Light index")
                    break
                except (URLError, TimeoutError):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Packaged Light did not serve its index in time") from None
                    time.sleep(0.25)
            else:
                raise ValueError(f"Packaged Light exited before startup: {process.returncode}")
            for route, (_, content_type) in ASSETS.items():
                with client.open(origin + route, timeout=5) as response:
                    if response.headers.get_content_type() != content_type or not response.read():
                        raise ValueError(f"Unexpected packaged asset at {route}")
            with client.open(origin + "/api/state", timeout=5) as response:
                state = json.load(response)
            if (state["connected"] is not False or state["port"] is not None
                    or state["auto_connect"]["remembered"] is not False or state["usb_session"] is not None
                    or [zone["channel"] for zone in state["channels"]] != list(range(1, 9))):
                raise ValueError("Packaged Light did not start disconnected with eight channel records")
        finally:
            _stop(process)
            log.seek(0)
            print(log.read().decode(errors="replace"), end="")
    print("PASS: packaged local index, CSS, JavaScript, and disconnected API state")


def _check_upgrade(executable: Path, replacement: Path) -> None:
    records = [inspect_executable(path, releases.read_asset(path, releases.WINDOWS.limit), development=True)
               for path in (executable, replacement)]
    current, candidate = (releases.WINDOWS.version(record.version) for record in records)
    if current is None or candidate is None or candidate <= current:
        raise ValueError('The packaged replacement must be a strictly newer stable Light version.')


def smoke_restart(executable: Path, replacement: Path | None = None) -> None:
    """Test only a scratch copy, using the real replacement, receipt, and rollback code."""
    if os.name != 'nt':
        raise ValueError('Packaged restart smoke requires native Windows.')
    _smoke_origin()
    if replacement is not None:
        _check_upgrade(executable, replacement)
    new_image = replacement or executable
    expected = windows_updater.file_digest(new_image)
    with tempfile.TemporaryDirectory(prefix='light-restart-') as folder:
        root = Path(folder)
        target = root / EXE
        shutil.copy2(executable, target)
        original = windows_updater.file_digest(target)
        profile = root / 'profile'
        profile.mkdir()
        processes = []

        def launch(path, *args):
            env = {**os.environ, 'LOCALAPPDATA': str(profile), 'PYINSTALLER_RESET_ENVIRONMENT': '1'}
            # A one-file child can briefly retain its working-directory handle
            # after termination on Windows. Keep cwd outside the scratch tree
            # being deleted; the executable and all update stages remain inside it.
            process = subprocess.Popen([str(path), *args], cwd=root.parent, env=env)
            processes.append(process)
            return process

        def stage_bad(path):
            data = b'MZ-not-a-runnable-image'
            path.write_bytes(data)
            return sha256(data).hexdigest()

        stage, digest = windows_updater.prepare_staged(target, stage_bad)
        try:
            windows_updater.install_staged(stage, target, digest, launch=launch, restart_args=('--no-browser',))
        except OSError as exc:
            # Windows reports 193 (bad EXE) or 216 (machine mismatch) for this fixture.
            if getattr(exc, 'winerror', None) not in (193, 216) or windows_updater.file_digest(target) != original:
                raise ValueError('The failed executable did not roll back to the exact previous EXE.') from exc
        else:
            raise ValueError('Windows unexpectedly executed the invalid test image.')
        finally:
            for process in processes:
                _stop(process)
            processes.clear()
        if not windows_updater.cleanup_stage(stage, target):
            raise ValueError('Could not clean the rollback test stage.')

        def stage_good(path):
            shutil.copy2(new_image, path)
            return expected

        stage, digest = windows_updater.prepare_staged(target, stage_good)
        try:
            windows_updater.install_staged(stage, target, digest, launch=launch, restart_args=('--no-browser',))
            deadline = time.monotonic() + 15
            while stage.exists() and time.monotonic() < deadline:
                time.sleep(.25)
            if stage.exists() or windows_updater.file_digest(target) != expected:
                raise ValueError('Windows restart did not confirm and clean up the previous EXE.')
        finally:
            for process in processes:
                _stop(process)
    print('PASS: packaged Windows restart receipt, cleanup, and byte-identical rollback (scratch copy only)')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("archive", nargs="?", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--smoke", action="store_true", help="Start the Windows EXE and read its loopback HTTP surface")
    mode.add_argument("--smoke-restart", action="store_true", help="Verify restart and rollback using a scratch Windows EXE copy")
    parser.add_argument('--replacement', type=Path, help='Newer stable Windows bundle for --smoke-restart')
    args = parser.parse_args()
    if args.replacement is not None and not args.smoke_restart:
        parser.error('--replacement requires --smoke-restart')
    if args.smoke:
        smoke(args.executable)
        return
    if args.smoke_restart:
        smoke_restart(args.executable, args.replacement)
        return
    if args.archive is None:
        parser.error("pass the Light ZIP alongside the EXE (or specify --smoke or --smoke-restart)")
    inspect_executable(args.executable, releases.read_asset(args.executable, releases.WINDOWS.limit), development=True)
    verify_archive(args.executable, args.archive)
    print("PASS: native Light build identity, entry, web files, NWinfo, headless IPC, and CI ZIP; no legacy desktop/fan modules")


if __name__ == "__main__":
    main()
