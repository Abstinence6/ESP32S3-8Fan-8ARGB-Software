# Split Update Sources Implementation Plan

> **For agentic workers:** Use the existing TDD and independent review workflow. Implement the following bounded tasks, then review their integration.

**Goal:** Make Software consume and publish independent component releases.

**Architecture:** Retain the existing Windows and firmware UI flows. Route requests and validate release provenance per component inside `github_updates.py`; build Software releases without requiring firmware source or artifacts.

**Tech Stack:** Python 3.12, unittest, PySide6, PyInstaller, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-02-split-update-sources-design.md`

## Global constraints

- Exact Software/Firmware repositories and existing archive formats from the spec.
- Preserve explicit installation confirmation, rollback and firmware target checks.
- No publication from ordinary branches or pull requests.
- No silent legacy source fallback or combined-release requirement.

## Review focus

- Same tag in two repositories must not allow component/package substitution.
- One repository with no releases must not block the other's updater.
- Errors must identify the requested component and source.
- All UI and OTA callers must use the intended component.
- Release ZIP contents and embedded build version must agree with the selected source commit and tag.

## Task 1: Component-specific update discovery

Files: `pc_app/github_updates.py`, `pc_app/tests/test_github_updates.py`.

- [ ] Add failing behavioral tests for independent endpoints, versions, missing releases and wrong-source assets.
- [ ] Implement per-component discovery and download provenance checks while retaining the existing `Release`/download contract where practical.
- [ ] Run updater, Windows updater and firmware-package tests.

## Task 2: Software release build and documentation

Files: `.github/workflows/windows-app.yml`, `README.md`, `pc_app/README.md`, relevant current update docs.

- [ ] Build and test on branches and pull requests, including helper-script changes.
- [ ] Build a stable tagged Windows ZIP and publish it only for a valid version tag, without firmware build dependencies.
- [ ] Run the complete Qt-enabled application tests in Windows CI; verify packaging with the existing bundle checker and checksum/manifest validation.
- [ ] Document independent sources, one-time installation of the migrated app and version continuation.

## Integration

- [ ] Independently review the changed code and workflow; address material findings.
- [ ] Verify the final diff, test results and remote branch CI.
- [ ] Deliver the implementation and reviewable GitHub change with exact test/build status.
