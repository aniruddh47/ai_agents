"""Minimal environment for user project processes; never inherit backend secrets."""

from __future__ import annotations

import os


_COMMON = {"PATH", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR",
           "SYSTEMDRIVE", "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
           "COMSPEC", "PATHEXT", "HOME"}


def sanitized_process_environment() -> dict[str, str]:
    """Keep runtime discovery and temp paths while excluding keys, tokens, and app config."""
    return {key: value for key, value in os.environ.items() if key.upper() in _COMMON}
