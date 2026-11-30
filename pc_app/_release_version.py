"""Stable release metadata is generated at build time, never guessed at runtime."""
try:
    from _build_version import APP_VERSION, APP_COMMIT
except ImportError:
    try:
        from ._build_version import APP_VERSION, APP_COMMIT
    except ImportError:
        APP_VERSION = "development"
        APP_COMMIT = "unknown"
