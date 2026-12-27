"""Local settings for the optional, isolated research evidence service."""

import os
from pathlib import Path

from .paths import get_runtime_root


def v2_paths() -> tuple[str, str]:
    """Return the independent v2 interpreter and checkout configured by the operator."""
    return os.getenv("VIBE_EVIDENCE_V2_PYTHON", ""), os.getenv("VIBE_EVIDENCE_V2_ROOT", "")


def evidence_settings() -> tuple[Path, str]:
    """Keep the archive outside the model's project files."""
    return get_runtime_root() / "evidence", os.getenv("VIBE_EVIDENCE_DSN", "")
