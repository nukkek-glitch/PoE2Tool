"""Where files live, both when run from source and when packaged as a .exe (PyInstaller)."""

from __future__ import annotations

import sys
from importlib import resources
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Folder for config.toml and the cache: next to the .exe, or the current folder from source."""
    return Path(sys.executable).resolve().parent if is_frozen() else Path.cwd()


def read_resource(name: str) -> bytes:
    """Read a file shipped inside the poe2pricer package (e.g. 'static/index.html')."""
    if is_frozen():
        bundled = Path(getattr(sys, "_MEIPASS", "")) / "poe2pricer" / name
        if bundled.exists():
            return bundled.read_bytes()
    return resources.files("poe2pricer").joinpath(name).read_bytes()
