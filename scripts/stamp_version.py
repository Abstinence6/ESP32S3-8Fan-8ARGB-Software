"""Stamp exact build identity; untagged builds are not assigned release numbers."""
from __future__ import annotations
import argparse
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]

def stamp(component, version, commit, root=ROOT):
    if version != "development" and not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Invalid stable release tag")
    if commit != "unknown" and not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Invalid source commit")
    if version != "development" and commit == "unknown":
        raise ValueError("A stable release must have a source commit")
    if component == "windows":
        dest = root / "pc_app" / "_build_version.py"
        data = f'APP_VERSION = "{version}"\nAPP_COMMIT = "{commit}"\n'
    elif component == "firmware":
        dest = root / "include" / "GeneratedReleaseVersion.h"
        data = f'#pragma once\n#define FANARGB_RELEASE_VERSION "{version}"\n#define FANARGB_BUILD_COMMIT "{commit}"\n'
    else:
        raise ValueError("Invalid component")
    dest.write_text(data, encoding="ascii")
    return dest

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--component", choices=("windows", "firmware"), required=True)
    parser.add_argument("--version", default="development")
    parser.add_argument("--commit")
    args = parser.parse_args()
    commit = args.commit
    if commit is None:
        try:
            commit = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
                stderr=subprocess.DEVNULL).strip()
            # A local working tree may not match HEAD. Don't claim it does.
            if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip():
                commit = "unknown"
        except (OSError, subprocess.CalledProcessError):
            commit = "unknown"
    print(stamp(args.component, args.version, commit))

if __name__ == "__main__":
    main()
