"""Fail packaging if the embedded CLI requests elevation.

pefile is installed on Windows with PyInstaller. Read the actual PE resource
rather than trusting the modified MSBuild project or scanning random strings.
"""
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


def check_manifest(data):
    root = ET.fromstring(data.rstrip(b"\x00"))
    levels = [node.attrib.get("level") for node in root.iter()
              if node.tag.rsplit("}", 1)[-1] == "requestedExecutionLevel"]
    if levels != ["asInvoker"]:
        raise ValueError(f"NWinfo must run asInvoker; found {levels}")
    if any(node.attrib.get("uiAccess", "false").lower() != "false"
           for node in root.iter()
           if node.tag.rsplit("}", 1)[-1] == "requestedExecutionLevel"):
        raise ValueError("NWinfo must not request UIAccess")


def verify(path: Path):
    import pefile
    pe = pefile.PE(str(path), fast_load=True)
    try:
        pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        entries = pe.DIRECTORY_ENTRY_RESOURCE.entries
        resources = [entry for entry in entries if entry.id == 24]
        if len(resources) != 1:
            raise ValueError("NWinfo PE must have a manifest")
        checked = 0
        for name in resources[0].directory.entries:
            if name.id != 1:
                continue
            for lang in name.directory.entries:
                info = lang.data.struct
                check_manifest(pe.get_data(info.OffsetToData, info.Size))
                checked += 1
        if not checked:
            raise ValueError("NWinfo application manifest missing")
    finally:
        pe.close()


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
    print("PASS: bundled NWinfo requestedExecutionLevel=asInvoker")
