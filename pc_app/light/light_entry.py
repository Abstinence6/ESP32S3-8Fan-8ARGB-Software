"""Explicit PyInstaller entry; source users run `python -m pc_app.light`."""
import os
import sys

# Windowed PyInstaller builds do not provide streams. esptool flushes them.
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w', encoding='utf-8')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w', encoding='utf-8')

from pc_app.light.__main__ import main


if __name__ == "__main__":
    raise SystemExit(main())
