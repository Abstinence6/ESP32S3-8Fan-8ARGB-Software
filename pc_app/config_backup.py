"""Portable, sensitive-data-free Windows companion backup.

Only allowlisted QSettings values; no WLAN passwords, MQTT credentials,
hardware guard overrides or executable paths are exported.
"""
from __future__ import annotations

import json
import re

SCHEMA = 1
_ALLOWED = re.compile(
    r"^(?:source[1-8]|source2[1-8]|groupSensors[1-8]|"
    r"groupWeights[1-8]|dualEnabled[1-8]|customCurves|"
    r"autoProfiles|smoothTemperatures|minimizeToTray|"
    r"sacnEnabled|argbStudioPreset|nwinfoProviders|"
    r"fanGroupsV1|fanHealthRefsV1|appProfileRulesV1|appProfilesEnabled|"
    r"reactiveHostSourcesV1|caseLayoutV1|caseGeometryV1|caseFanSizesV1|gameSyncV1|installedChannelMaskV1)$"
)


def export_settings(settings) -> dict:
    values = {}
    for key in settings.allKeys():
        if _ALLOWED.fullmatch(key):
            value = settings.value(key)
            if isinstance(value, (int, float, str, bool)) and len(str(value)) <= 25000:
                values[key] = str(value)
    return {"schema": SCHEMA, "application": "FanARGBControl", "settings": values}


def validate_backup(data: object) -> dict[str, str]:
    if (not isinstance(data, dict) or data.get("schema") != SCHEMA
            or data.get("application") != "FanARGBControl"):
        raise ValueError("Invalid or unsupported FanARGB backup")
    values = data.get("settings")
    if not isinstance(values, dict) or len(values) > 80:
        raise ValueError("Invalid settings collection")
    for key, value in values.items():
        if (not isinstance(key, str) or not _ALLOWED.fullmatch(key)
                or not isinstance(value, str) or len(value) > 25000):
            raise ValueError("Untrusted setting key or value")
    # New structured preferences have their own strict validators. A backup
    # never carries full process paths, credentials or arbitrary executable code.
    try:
        from .fan_groups import loads as groups_loads
        from .application_profiles import loads as app_loads
        from .tach_health import load_references
        from .reactive_argb import load_slots
        from .case_layout import loads as case_loads, validate_installed_mask, FAN_SIZE, FAN_SIZES_MM
        from .case_geometry import CaseGeometry
        from .game_sync import loads as game_loads
    except ImportError:
        from fan_groups import loads as groups_loads
        from application_profiles import loads as app_loads
        from tach_health import load_references
        from reactive_argb import load_slots
        from case_layout import loads as case_loads, validate_installed_mask, FAN_SIZE, FAN_SIZES_MM
        from case_geometry import CaseGeometry
        from game_sync import loads as game_loads
    for key, reader in (("fanGroupsV1", groups_loads),
                        ("appProfileRulesV1", app_loads),
                        ("fanHealthRefsV1", load_references),
                        ("reactiveHostSourcesV1", load_slots), ("caseLayoutV1", case_loads), ("gameSyncV1", game_loads), ("installedChannelMaskV1", validate_installed_mask)):
        if key in values:
            reader(values[key])
    sizes=[FAN_SIZE]*8
    if "caseFanSizesV1" in values:
        sizes=json.loads(values["caseFanSizesV1"])
        if not isinstance(sizes,list) or len(sizes)!=8 or any(type(v) is not int or v not in FAN_SIZES_MM for v in sizes):
            raise ValueError("Invalid fan sizes")
    if "caseGeometryV1" in values:
        CaseGeometry.loads(values["caseGeometryV1"],sizes)
    return values


def restore_settings(settings, data: object) -> int:
    validated = validate_backup(data)
    for key, value in validated.items():
        settings.setValue(key, value)
    settings.sync()
    return len(validated)


def to_json(settings) -> str:
    return json.dumps(export_settings(settings), indent=2, ensure_ascii=False) + "\n"


def from_json(source: str) -> dict:
    return json.loads(source)
