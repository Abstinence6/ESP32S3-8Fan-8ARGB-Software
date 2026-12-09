# Named Light lighting profiles

Profiles are stored on the PC. **Save as** and **Update** read the selected,
visible, available zones from the current USB or paired LAN controller session.
They do not store a queued command or automatically reapply a profile after
reconnection. A named profile has its own revision so a dialog cannot apply,
overwrite, rename, or delete a changed entry.

## Captured settings

Every profile includes its exact zone scope, modes, brightness, native effect
parameters, and active group configuration. Group member order, active mask,
positions, and angles are retained. Group boot preferences stay on the device;
the profile operation does not change them.

On supported C6 firmware, a capture also includes the configured physical XYZ
rows belonging to those zones, even if their current lighting mode is static.
The shared case dimensions are included with these rows. A profile does not
capture unselected physical rows. No historical device geometry revision is
stored in a portable profile.

Active C6 reactive effects include their scalar source slot and effect settings.
Every referenced slot must already be bound to a currently available NWinfo
sensor in this controller session. The profile stores only those slot/source
preferences, by sensor ID. A source missing from the current PC, an unbound
slot, a device-local source unsupported by Light, or an unsupported capability
prevents capture/application as appropriate. Empty or stale readings are never
substituted with zero. On application, all referenced sources are checked before
device writes and again before committing the PC preferences.

Active audio effects include their effect parameters. **Audio capture consent is
never saved, imported, or granted by applying a profile.** If audio input has not
already been enabled in the current session, enable it separately. Existing
capture in the same session keeps its existing consent. A new controller session
does not inherit old consent.

External RGB streams, cooling, credentials, MQTT settings, firmware, portable
case-editor state, and device boot-effect saves are outside this profile format.
Main ARGB import keeps its existing restricted behavior; it does not import Main
host streams, active reactive/audio scenes, or capture grants.

## Apply order and partial results

Application first checks profile structure, exact channels, session, available
zones, firmware capabilities, group scope, source availability, and the complete
write plan. Profiles using a sensor slot also reject an active reactive zone
outside their scope that references the same slot. This conservative rule applies
even when the existing PC binding happens to match; include the related zone in
the profile to change shared preferences together.

If XYZ is included, Light reads a fresh complete snapshot and merges only the
included rows. All other physical rows are retained. The proposed shared case
dimensions must contain every configured center, including unselected rows.
The geometry is saved through one `SPATIAL3D APPLY` operation with the fresh
revision, followed by a full snapshot comparison. Firmware without
`SPATIAL3D_TX=1` can still be read, but cannot apply a profile containing XYZ.
A revision conflict stops before lighting writes. A lost acknowledgement is
unconfirmed and is never retried automatically.

Lighting commands run only after geometry is confirmed. A fresh zone/group/effect
readback must match the requested lighting settings. Sensor preferences are
committed on the PC only after all device settings are confirmed, and only if
the same session and available sources still match. Unreferenced PC slots are
preserved within the same session.

**The whole profile is not an atomic transaction.** Atomicity covers the single
XYZ save. Geometry, several lighting commands, and PC bindings are distinct
steps. A later failure can leave earlier settings applied; Light does not claim
rollback and does not replay commands. The failure dialog shows each zone and
separate geometry/binding results:

| Receipt state | Meaning |
| --- | --- |
| `verified` | A fresh device readback matches the requested zone/geometry, or the PC binding commit completed. |
| `failed` | A complete refusal or fresh readback shows the requested settings were not fully applied. |
| `unconfirmed` | An attempted step lacks trustworthy confirmation; an acknowledgement alone does not confirm a zone. |
| `not_attempted` | The step was not reached, or an untouched zone still differs after an earlier refusal. |
| `not_included` | Geometry or bindings are absent from this profile. |

After a complete, framed lighting-command refusal, Light performs one readback
to distinguish confirmed earlier zones from failed and unattempted zones. On a
timeout or malformed reply it stops reading that transport and retires the
session. Previously acknowledged zones remain unconfirmed if no fresh readback
was obtained. A displayed receipt from a lost/replaced connection is explicitly
labeled as the result of the earlier attempt, not current device state.

## Exchange and bank compatibility

Existing local bank v1 files and Main ARGB profile JSON still load. Plain
static/native/group profiles continue to export in the established Main ARGB v2
shape, with neutral host/audio fields. Extended profiles export in the native
Light envelope so XYZ and source preferences cannot be silently discarded:

```json
{
  "application": "FanARGBLight",
  "version": 1,
  "profiles": [
    {
      "name": "Desk",
      "scene": {
        "zones": [
          {"channel": 1, "effect": "solid", "brightness": 70, "color": "#010203"}
        ],
        "groups": [],
        "geometry": {
          "version": 1,
          "box": [555, 250, 493],
          "channels": [
            {"channel": 1, "kind": "FAN", "center": [199, 99, 181],
             "u": [1000, 0, 0], "v": [0, -1000, 0], "size": 120}
          ]
        }
      }
    }
  ]
}
```

`geometry` and `bindings` are optional scene fields. A binding row is
`{"slot": 1, "source": "temp:nwinfo/cpu/package"}`. Its slot must be referenced
by a reactive zone (`rfx.source = 24 + slot`); every referenced slot must appear
exactly once. Reactive zones use `effect: "reactive"` plus `rfx`; audio zones use
`effect: "audio"` plus `audio`. These objects contain the same validated effect
parameters as Light's typed effect API, without capture consent or boot state.

Imports are previewed and validated as a complete bounded batch before a bank
write. Duplicate JSON keys, unknown fields, invalid geometry, conflicting names,
missing bindings, grants, or mixed non-lighting content reject the batch. Import
and export work offline. Importing an unavailable sensor preference is allowed
for portability; applying it still requires that sensor on the current PC.
Limits remain 64 profiles, 64 KiB per exchange, and 512 KiB for the bank.

Banks containing extended entries are saved as local bank version 2; entries
keep their existing IDs and revisions. The local-bank version is distinct from
native exchange version 1. Plain banks keep version 1. Older Light releases
cannot interpret extended banks; export profiles before downgrading.

## API receipt

`ProfileBank.operate(controller, action, value, session, *, inputs=None)` accepts
the session's `LightingInputs` owner. The default remains compatible with
callers handling plain profiles. Plain profile success retains
`{"verified": [1, 2]}`. Extended success adds `profile_apply`:

```json
{
  "verified": [1, 2],
  "profile_apply": {
    "complete": true,
    "zones": [{"channel": 1, "state": "verified"}, {"channel": 2, "state": "verified"}],
    "geometry": {"state": "verified", "channels": [1, 2]},
    "bindings": {"state": "not_included", "slots": []}
  }
}
```

An apply failure carries a `RequestError.profile_apply` receipt, serialized as
`profile_apply` beside the HTTP `error`. Validation failures before an apply
operation is established may have only the usual error. Transport exceptions
keep their original causes and session-retirement behavior; the bank recovers
the receipt through those causes. The browser's shared request helper carries
the receipt on the thrown Error for the profile dialog.

## Verification

`test_light_profiles_extended.py` covers native round trips, live source
availability, consent isolation, current-session restoration, shared slot scope,
preserving unselected XYZ rows, global dimensions, CAS conflict, missing ACKs,
and per-zone partial receipts through production USB serialization and the real
authenticated `C6Wire`/`LanDevice` path. Existing Main and plain profile tests
remain in place. Browser coverage exercises native file preview/download and
per-zone failure display against the production loopback HTTP server; real
Chromium execution is required by the browser gate.
