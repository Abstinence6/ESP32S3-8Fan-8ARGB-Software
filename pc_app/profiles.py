"""Named safe monotonic cooling presets; flashing happens only on user approval."""
from __future__ import annotations

from typing import Sequence

PRESETS: dict[str, list[tuple[int, int]]] = {
    "Silent": [(15, 20), (40, 20), (55, 30), (75, 75), (100, 100)],
    "Quiet": [(20, 25), (40, 30), (55, 45), (70, 75), (90, 100)],
    "Balanced": [(25, 35), (35, 45), (50, 65), (65, 85), (80, 100)],
    "Performance": [(25, 45), (35, 55), (45, 75), (55, 95), (70, 100)],
    "Maximum": [(25, 100), (35, 100), (50, 100), (65, 100), (80, 100)],
}


def validate_profiles(curves: Sequence[list[tuple[int, int]]]) -> bool:
    from .protocol import validate_curve
    return len(curves) == 8 and all(validate_curve(c) for c in curves)
