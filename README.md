# ESP32S3-8Fan-8ARGB-Software

Windows companion application, Python sources, tests and Windows EXE build.

Start with [pc_app/README.md](pc_app/README.md). Run `python -m unittest discover -s pc_app/tests -v`. The `scripts/` helpers are retained for package generation and image-validation tests. Firmware configuration tests are maintained in the Firmware repository.

## Independent updates

| Component | Stable release source | Package |
| --- | --- | --- |
| Windows application | [Software Releases](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB-Software/releases) | `FanARGBControl-Windows.zip` |
| ESP32 firmware | [Firmware Releases](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB-Firmware/releases) | `ESP32S3-N16R8-PROTOTYPE-R2-firmware.zip` |

Each updater checks its own repository and compares release versions independently.
Each package records its source commit in the manifest.
A missing Firmware release does not block Windows application updates, and
vice versa. Release pages and package URLs must belong to the selected
repository; the existing checksum, manifest and hardware-target checks apply.

Install the first migrated Windows EXE manually from Software Releases. Older
EXEs still contain the combined repository's update address. Later updates can
use the application's normal confirmation and restart flow. Updating the
Windows application does not require reflashing the controller.

The Windows workflow builds development artifacts on branches and pull requests.
A stable `vX.Y.Z` tag builds and publishes only the Windows ZIP, with its exact
version and commit embedded. Continue version numbering above the installed
combined release; `v1.0.41` was the last combined stable release when this
migration was prepared, so the first independent version should be at least
`v1.0.42`. Software and Firmware tags need not match.

Firmware publication is managed in the Firmware repository. Until it has a
stable release with the expected package, the firmware updater reports that
source as unavailable. Hardware design files remain in the Hardware repository.

## Related repositories

- [Software](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB-Software)
- [Firmware](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB-Firmware)
- [Hardware](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB-Hardware)

## Migration

- Source: [ESP32S3-8Fan-8ARGB at `3f2ec598be1e`](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB/tree/3f2ec598be1e832601decf4e3de2f78e218c3cfb).
- Filtered Git history; commit IDs change after filtering. Original source, branches and releases are untouched.
- [Original project documentation](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB/blob/3f2ec598be1e832601decf4e3de2f78e218c3cfb/README.md).
- [Existing combined releases](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB/releases) are historical downloads for older installations.
- The old combined release workflow is archived. The active Windows workflow publishes Software independently; the migrated updater uses the two component repositories above.
