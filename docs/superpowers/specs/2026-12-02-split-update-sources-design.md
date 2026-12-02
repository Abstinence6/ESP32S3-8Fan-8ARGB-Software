# Separate Software and Firmware update sources

## Intent

Adapt the Windows companion to the newly separated repositories. The user explicitly asked to do Software first after the repository review.

## Decisions

- Windows releases come from `Abstinence6/ESP32S3-8Fan-8ARGB-Software`; firmware releases come from `Abstinence6/ESP32S3-8Fan-8ARGB-Firmware`.
- Existing UI callers already select `windows` or `firmware`. Keep those separate flows and their existing installation confirmations.
- A missing release in one repository must not prevent checking the other. Report the missing component and source clearly. Do not silently return packages from the old combined repository.
- Bind each accepted release page and asset URL to the selected component's repository. Preserve manifest, checksum, board, archive and OTA validation.
- Keep the current package names and formats. Provide a Software-only Windows release build on stable version tags, with the release version and source commit stamped into the EXE. Ordinary branch/PR builds remain development artifacts.
- Continue stable version numbering beyond the last combined release (`v1.0.41` at review time), rather than making existing installations appear newer than the migrated app.

## Approaches

Changing the shared repository constant alone cannot serve two independent sources. Maintaining a silent legacy fallback would hide incomplete migration. Use explicit per-component routing in the existing updater and a Software-only release pipeline.

## Scope and evidence

This change covers Software's discovery, package validation, build/release configuration and current update documentation. Hardware does not supply executable updates. Firmware release publication is a separate repository task; before its first release, Software must show an accurate unavailable-release message. Previously identified fan-control and E1.31 defects are outside this migration change.

Verify real release parsing/downloads with controlled network responses, including cross-repository substitution, independently versioned components and missing releases. Run the existing application tests and a Windows CI build before completion.
