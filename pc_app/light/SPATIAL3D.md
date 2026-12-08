# Physical XYZ groups in Light

The Light case editor can write the physical geometry used by C6 XYZ group
layouts 25–32. The protocol requires `TARGET=ESP32C6_LIGHT` and `SPATIAL3D=1`.
The same typed operations work over verified USB and authenticated C6 LAN.

## Editing and confirmation

Open **Геометрія зони → Фізична геометрія XYZ у контролері**. **Зчитати XYZ**
shows the actual persisted box and selected channel geometry. **Записати XYZ
зони** writes the box and selected fan/strip from the local case draft. Editing,
dragging, rotating, changing the view, and opening the page do not write XYZ.
The status distinguishes a matching confirmed geometry from local changes.

When a group selects an XYZ layout, **Застосувати** captures the current box,
all group member geometries and the device session. It writes any changed box
and rows, requires a complete matching readback after every persisted command,
then applies the group. Geometry mismatch, lost session or unavailable channels
stop the operation before group apply. There is no automatic retry. Earlier
successful geometry writes can remain saved when a later command fails; reread
the controller before another attempt.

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
`action: "spatial_set"` and a value containing `box` plus one to eight unique
`channels` rows:

```json
{
  "box": [391, 205, 325],
  "channels": [
    {"channel": 1, "kind": "FAN", "center": [199, 99, 181],
     "u": [1000, 0, 0], "v": [0, -1000, 0], "size": 120}
  ]
}
```

The JSON result always contains `version: 1`, `box`, a configured channel
`mask`, and all eight ordered rows. Unconfigured rows have kind `NONE` and
zero coordinates. The parser requires the full mask/row agreement and rejects
duplicate fields, malformed vectors and missing records.

`SPATIAL3D?` returns one `SPATIAL3D VERSION=1 X=... Y=... Z=... MASK=...`
header, eight `SPATIAL3D_CH CH=... KIND=... CENTER=... U=... V=... SIZE=...`
rows, and `SPATIAL3D_END`. Writes are `SPATIAL3D BOX x y z` or
`SPATIAL3D SET ch FAN|STRIP cx cy cz ux uy uz vx vy vz size`, acknowledged by
`OK SPATIAL3D_SAVED`. The backend reads back immediately after each write.

Legacy group IDs and 2D coordinate bounds remain unchanged. XYZ groups may
return zero XY placeholders, because their actual geometry is the separate
SPATIAL3D table. The old standalone 2D Python illustration explicitly rejects
XYZ layouts rather than pretending XY is physical XYZ.
