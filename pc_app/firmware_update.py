"""ESP32-S3 firmware flashing helper for app-only and N16R8 merged BINs.

Explicitly authorized update actions write a verified image. Automatic USB
application updates additionally read and validate the actual partition table
and the active OTA slot. A merged flash at 0x0 overwrites NVS.
"""
from __future__ import annotations

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from collections.abc import Callable
import hashlib
import os
import re
import sys
import struct
from tempfile import TemporaryDirectory
from pathlib import Path

try:
    from .serial_owner import SerialFlashLease
except ImportError:
    from serial_owner import SerialFlashLease


def inspect_firmware(path: str) -> tuple[str, int]:
    """Validate the ESP32-S3 application image, segments, checksum and SHA.

    ESP image header: 8 bytes + 16-byte extended header. The target
    esp_chip_id_t is at offsets 12-13 and ESP32-S3 is 0x0009.
    Never accept a bare magic byte or an image built for another ESP32.
    """
    file = Path(path)
    if file.suffix.lower() != ".bin" or not file.is_file():
        raise ValueError("Вибери файл firmware.bin")
    return _inspect_application_bytes(file.read_bytes())


def _inspect_application_bytes(data: bytes) -> tuple[str, int]:
    """Validate the complete ESP32-S3 *application* structure and digest."""
    size = len(data)
    if not 1024 <= size <= 4 * 1024 * 1024 or len(data) < 24:
        raise ValueError("Некоректний розмір прошивки")
    if data[0] != 0xE9 or not 1 <= data[1] <= 16:
        raise ValueError("Файл не є стандартним ESP firmware image")
    if int.from_bytes(data[12:14], "little") != 0x0009:
        raise ValueError("Образ призначений не для ESP32-S3 (chip_id != 9)")
    if data[23] not in (0, 1):
        raise ValueError("Некоректний прапорець SHA-256 в ESP image")
    # Bootloader is a valid ESP image too; accepting the magic anywhere in the
    # first 8 KiB can mistake an embedded string for an app descriptor.
    # ESP-IDF stores esp_app_desc_t at the beginning of the DROM segment
    # (some toolchains prepend 32 reserved bytes). Validate that placement.
    app_magic = bytes.fromhex("3254cdab")
    app_descriptor_found = False
    cursor = 24
    check = 0xEF
    for _segment in range(data[1]):
        if cursor + 8 > size:
            raise ValueError("Заголовок сегмента виходить за межі BIN")
        address = int.from_bytes(data[cursor:cursor + 4], "little")
        length = int.from_bytes(data[cursor + 4:cursor + 8], "little")
        cursor += 8
        if not address or length == 0 or length > size - cursor:
            raise ValueError("Некоректна адреса чи розмір ESP image сегмента")
        segment = data[cursor:cursor + length]
        # ESP32-S3 DROM maps to 0x3c000000..0x3dffffff. Only a descriptor
        # at the start of a mapped DROM segment proves this is an app image.
        if 0x3C000000 <= address < 0x3E000000 and (
            segment[:4] == app_magic or segment[32:36] == app_magic
        ):
            app_descriptor_found = True
        for byte in segment:
            check ^= byte
        cursor += length
    if not app_descriptor_found:
        raise ValueError("Немає ESP application descriptor у DROM: bootloader/merged BIN заборонено")
    checksum_at = ((cursor + 16) // 16) * 16 - 1
    if checksum_at >= size or data[checksum_at] != check:
        raise ValueError("Пошкоджено контрольну суму сегментів ESP32-S3")
    image_end = checksum_at + 1
    if data[23] == 1:
        if size != image_end + 32:
            raise ValueError("Некоректна довжина SHA-256 ESP image")
        if data[image_end:] != hashlib.sha256(data[:image_end]).digest():
            raise ValueError("SHA-256 усередині прошивки не збігається")
    elif size != image_end:
        raise ValueError("Неочікувані дані після ESP image")
    digest = hashlib.sha256(data).hexdigest()
    return digest, size


FULL_APP_OFFSET = 0x10000
FULL_FLASH_LIMIT = 16 * 1024 * 1024


def inspect_full_firmware(path: str) -> tuple[str, int]:
    """Validate a merged ESP32-S3/N16R8 boot+partitions+app image for 0x0.

    The known release manifest and SHA-256 are validated separately by the
    updater. Structural checks prevent treating an app-only image as FULL.
    """
    file = Path(path)
    if file.suffix.lower() != ".bin" or not file.is_file():
        raise ValueError("Потрібен повний ESP32-S3 BIN")
    data = file.read_bytes()
    size = len(data)
    if size < FULL_APP_OFFSET + 1024 or size > FULL_FLASH_LIMIT:
        raise ValueError("Некоректний розмір повної прошивки N16R8")
    for kind, start in (("bootloader", 0), ("application", FULL_APP_OFFSET)):
        if data[start] != 0xE9 or not 1 <= data[start + 1] <= 16:
            raise ValueError(f"Немає ESP image у {kind} (0x{start:X})")
        if int.from_bytes(data[start + 12:start + 14], "little") != 9:
            raise ValueError(f"{kind}: прошивка не для ESP32-S3")
    if data[0x8000:0x8002] != b"\xAA\x50":
        raise ValueError("Немає таблиці розділів за адресою 0x8000")
    if data[0xE000:0xE100] == b"\xFF" * 0x100:
        raise ValueError("Немає boot_app0 за адресою 0xE000")
    if data[0x9000:0xE000] != b"\xFF" * (0xE000 - 0x9000):
        raise ValueError("Повна прошивка містить неочікувані дані у NVS-області")
    _inspect_application_bytes(data[FULL_APP_OFFSET:])
    return hashlib.sha256(data).hexdigest(), size


def inspect_flash_image(path: str) -> tuple[str, int, str]:
    """Digest, byte size, flash offset; never infer the offset from filename."""
    data = Path(path).read_bytes()
    if len(data) > FULL_APP_OFFSET and data[0x8000:0x8002] == b"\xAA\x50":
        digest, size = inspect_full_firmware(path)
        return digest, size, "0x0"
    digest, size = inspect_firmware(path)
    return digest, size, "0x10000"


def flash_command(port: str, path: str) -> list[str]:
    if not (re.fullmatch(r"COM[1-9][0-9]*", port, flags=re.IGNORECASE) or port.startswith("/dev/")):
        raise ValueError("Необхідно вибрати Serial порт ESP32-S3")
    _sha, _size, offset = inspect_flash_image(path)
    return [
        "--chip", "esp32s3", "--port", port, "--baud", "460800",
        "write_flash", offset, str(Path(path).resolve()),
    ]


def verified_ota_slot(table: bytes, active_offset: int, image_size: int) -> int:
    """Validate the device's ESP-IDF partition table before writing app0/app1.

    The address comes from live OTA? readback on this connection, never from a
    filename or an assumed second-slot address. No data/bootloader write is
    allowed. Reject missing MD5, overlap, encrypted app or unexpected layout.
    """
    if len(table)!=0x1000 or type(active_offset) is not int or not 1024<=image_size<=4*1024*1024:
        raise ValueError("Некоректна таблиця розділів ESP32")
    entries=[];slots={};verified=False
    for cursor in range(0,0xC00,32):
        row=table[cursor:cursor+32]
        if row[:2]==b"\xeb\xeb":
            if row[2:16]!=b"\xff"*14 or row[16:]!=hashlib.md5(table[:cursor]).digest():
                raise ValueError("MD5 таблиці розділів не збігається")
            verified=True
            if any(v!=255 for v in table[cursor+32:0xC00]):
                raise ValueError("Неочікувані записи після MD5 таблиці")
            break
        if row[:2]!=b"\xaa\x50":
            break
        _,kind,subtype,offset,size,_name,flags=struct.unpack("<HBBII16sI",row)
        if offset<0x9000 or offset%0x1000 or not size or size%0x1000 or offset+size>FULL_FLASH_LIMIT:
            raise ValueError("Некоректні межі розділу ESP32")
        if any(offset<hi and lo<offset+size for lo,hi in entries):
            raise ValueError("Розділи ESP32 перекриваються")
        entries.append((offset,offset+size))
        if kind==0:
            if subtype not in (0x10,0x11) or subtype in slots or offset%0x10000 or flags:
                raise ValueError("Непідтримуваний application-розділ")
            slots[subtype]=(offset,size)
    if not verified or set(slots)!={0x10,0x11} or slots[0x10][0]!=FULL_APP_OFFSET or slots[0x10][1]!=slots[0x11][1]:
        raise ValueError("Не підтверджено два рівні OTA application-слоти")
    for offset,size in slots.values():
        # esptool erases complete sectors; never cross the partition boundary.
        if active_offset==offset and ((image_size+0xfff)//0x1000)*0x1000<=size:
            return offset
    raise ValueError("Активний OTA-слот не збігається з таблицею або образ завеликий")


def flash_preflight(pc_state: str, *, is_proxy: bool, agent_handoff: bool = False) -> None:
    """Block active PC power and USB proxy callers without a managed handoff.

    An unknown power sensor cannot verify electrical isolation. The UI displays
    an inline hardware caution; writing requires a separate explicit click.
    """
    if str(pc_state).lower() == "on":
        raise ValueError("ПК увімкнений: перепрошивання заборонено")
    if is_proxy and not agent_handoff:
        raise ValueError("USB COM-порт утримує фоновий агент; потрібне узгоджене звільнення")


def flash_firmware(port: str, path: str, expected_sha256: str | None = None, *,
                   active_offset: int | None = None, agent_required: bool | None = None,
                   on_phase: Callable[[str, str], None] | None = None) -> None:
    if on_phase is not None:
        on_phase("validate_image", "Перевіряємо структуру та SHA-256 BIN…")
    digest, size, offset = inspect_flash_image(path)
    if active_offset is not None and offset!="0x10000":
        raise ValueError("Автоматичне USB-оновлення приймає лише application BIN")
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Файл прошивки змінився після вибору — запис скасовано")
    args = flash_command(port, path)
    # Windows --windowed builds have no stdout/stderr. esptool 4.x flushes
    # stdout during connection and writes progress directly to these streams.
    # Supply only missing streams, without capturing other threads' output or
    # retaining diagnostics; restore them even when esptool raises SystemExit.
    with ExitStack() as stack:
        if agent_required is not None:
            if on_phase is not None:
                on_phase("release_port", f"Очікуємо звільнення {port} для USB-запису…")
            lease = SerialFlashLease.acquire(port, required=agent_required)
            if lease is not None:
                stack.callback(lease.close)
            if inspect_flash_image(path) != (digest, size, offset):
                raise ValueError("BIN змінився під час звільнення USB COM-порту")
        for name, redirect in (("stdout", redirect_stdout), ("stderr", redirect_stderr)):
            if getattr(sys, name) is None:
                output = stack.enter_context(open(os.devnull, "w", encoding="utf-8"))
                stack.enter_context(redirect(output))
        import esptool  # bundled dependency in Windows EXE
        if active_offset is not None:
            if on_phase is not None:
                on_phase("validate_slot", "Зчитуємо і перевіряємо таблицю розділів та активний слот…")
            with TemporaryDirectory(prefix="fanargb-partitions-") as directory:
                table=Path(directory)/"partitions.bin"
                read_args=args[:-3]+["read_flash","0x8000","0x1000",str(table)]
                try:
                    esptool.main(read_args)
                except SystemExit as exc:
                    if exc.code not in (None,0):
                        raise
                # A failed/short read cannot be mistaken for an empty table.
                verified=verified_ota_slot(table.read_bytes(),active_offset,size)
                args[-2]=hex(verified)
            # The read-only probe may take time. Recheck the downloaded file
            # before issuing the actual write command.
            check,check_size,check_offset=inspect_flash_image(path)
            if (check,check_size,check_offset)!=(digest,size,offset):
                raise ValueError("BIN змінився під час перевірки розділів")
        if on_phase is not None:
            suffix = " · повний BIN скидає NVS" if offset == "0x0" else ""
            on_phase("write", f"Запис за адресою {args[-2]}… Не відключай USB{suffix}")
        esptool.main(args)
