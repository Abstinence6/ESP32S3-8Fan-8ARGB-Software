# Physical XYZ groups in Light

The Light case editor can write the physical geometry used by C6 XYZ group
layouts 25–32. Reading requires `TARGET=ESP32C6_LIGHT` and `SPATIAL3D=1`.
Atomic writes additionally require `SPATIAL3D_TX=1`. The same typed operations
work over verified USB and authenticated C6 LAN. Older firmware remains
readable; write controls explain that a firmware update is required. There is
no fallback to sequential BOX/SET writes.

## Editing and confirmation

Open **Геометрія зони → Фізична геометрія XYZ у контролері**. **Зчитати XYZ**
shows the actual persisted box and selected channel geometry, and records its
revision as the edit base. The write button is enabled after this explicit
read on firmware supporting atomic saves. Saving writes the box and selected
fan/strip from the local case draft as one complete configuration. Editing,
dragging, rotating, changing the view, and opening the page do not write XYZ.
The status distinguishes a matching confirmed geometry from local changes.

When a group selects an XYZ layout, **Застосувати** captures the current box,
all group member geometries and the device session. It uses the existing edit
base, or reads an initial snapshot when none has been read in this session.
The backend reads the current configuration, rejects a stale edit revision,
merges the requested rows while preserving all other rows, and sends exactly
one APPLY command containing the whole configuration. Firmware checks the
same revision again before saving, covering a writer racing the preflight.
A complete readback must match both the requested configuration and the
acknowledged revision before the group is applied.

Background group readbacks do not silently replace the original edit base.
After a conflict, use **Зчитати XYZ**, review the draft, and explicitly save
again. Invalid input, unavailable changed channels, stale revisions, and NVS
failure do not partially change the stored geometry. A lost acknowledgement
has an **unconfirmed** outcome: the complete commit may already have succeeded.
Reconnect and reread before another attempt; no write is automatically retried.
Applying the lighting group is a separate command: failure there can leave the
fully saved geometry in place, but cannot leave a partially written geometry.

The box is shared by all XYZ groups. Explicitly changing it affects their
coordinate normalization. Changing one channel preserves every unrelated row.
**Відновити з ESP** restores group settings and LED angles; it does not silently
replace the local physical case geometry. Saving the group requires geometry
that still matches the draft. Lighting profiles keep their existing scope:
they do not back up or overwrite XYZ geometry, and applying an XYZ profile
requires configured current geometry for each group member.

## Coordinates and preview

The box dimensions are X depth, Y width and Z height, in millimetres, each
160–1000. Channel centers are integer coordinates from 0–1000 mm. A row has a
`FAN` or `STRIP` kind, orthonormal U/V basis vectors scaled by 1000, and a size:
fan diameter 40–300 mm or strip length 1–1000 mm. The firmware accepts small
integer rounding of unit vectors (squared norms 995000–1005000, absolute dot
product no more than 3000).

Fan LED points use the configured ring/hub partition, with outer radius 43%
and hub radius 9% of diameter. Rotation and reverse apply within each partition.
Strip points span the physical length; a one-LED strip samples its center.
The browser uses the same mapping and projections as the production C++ code.

| ID | UI name | Field |
| --- | --- | --- |
| 25 | XYZ · глибина | normalized X |
| 26 | XYZ · ширина | normalized Y |
| 27 | XYZ · висота | normalized Z |
| 28 | XYZ · діагональ | mean normalized X/Y/Z |
| 29 | XYZ · радіальна хвиля | distance from box center |
| 30 | XYZ · об’ємна сітка | product of three triangular grid fields |
| 31 | XYZ · обертальна площина | moving plane through XYZ |
| 32 | XYZ · рухоме джерело | distance from a moving source |

Normalization clamps physical points to the box for projection. The native
integer projection has 256 samples. A parity test compares 288 fan/strip,
ring/hub, rotation/reverse, time/direction combinations with the shipped browser
module (physical coordinates within 0.00015 mm, projection within one sample
due to C++ single precision). Screen colors remain an illustration: actual LED
output also depends on channel brightness, the current budget and hardware.

## Typed API and wire

Use the existing lighting endpoint with `action: "spatial_read", value: {}` or
`action: "spatial_set"` and a value containing the original snapshot's
`revision`, `box`, and one to eight unique `channels` rows:

```json
{
  "revision": 305419896,
  "box": [391, 205, 325],
  "channels": [
    {"channel": 1, "kind": "FAN", "center": [199, 99, 181],
     "u": [1000, 0, 0], "v": [0, -1000, 0], "size": 120}
  ]
}
```

An atomic snapshot contains `version: 2`, an unsigned 32-bit `revision`, `box`,
a configured channel `mask`, and all eight ordered rows. `revision` is an opaque
content token, **not** an increasing counter or a security signature. It uses
the checksum of the existing persisted record, so its storage layout remains
compatible with older firmware. An old read-only snapshot contains `version: 1`
without `revision`. Unconfigured rows have kind `NONE` and zero coordinates.
The parser requires full mask/row agreement and rejects duplicate fields,
malformed vectors/revisions and missing records.

`SPATIAL3D?` retains its version-1 reply for old clients. With `SPATIAL3D_TX=1`,
Light instead uses `SPATIAL3D SNAPSHOT`, which returns one header
`SPATIAL3D VERSION=2 REV=... X=... Y=... Z=... MASK=...`, eight
`SPATIAL3D_CH CH=... KIND=... CENTER=... U=... V=... SIZE=...` rows, and
`SPATIAL3D_END`.

The only write emitted by this client is:

```text
SPATIAL3D APPLY <base-revision> <box-x> <box-y> <box-z> <row-1> ... <row-8>
```

Each fixed-order row is `KIND cx cy cz ux uy uz vx vy vz size` (without a
channel number). All eight rows are present, including unchanged `NONE` rows
with ten zeros. The complete command is bounded below the 768-byte USB buffer;
secure LAN accepts commands up to 768 bytes inside its existing 2048-byte
encrypted envelope. Firmware acknowledges with
`OK SPATIAL3D_SAVED REV=<saved-revision>`. Light immediately reads a new
SNAPSHOT and checks the complete content and this exact revision.

Existing BOX/SET firmware commands are retained for legacy clients, but Light
never emits them. Their changes are visible to the content revision and thus
invalidate an outstanding atomic edit base when the content differs.

Legacy group IDs and 2D coordinate bounds remain unchanged. XYZ groups may
return zero XY placeholders, because their actual geometry is the separate
SPATIAL3D table. The old standalone 2D Python illustration explicitly rejects
XYZ layouts rather than pretending XY is physical XYZ.
