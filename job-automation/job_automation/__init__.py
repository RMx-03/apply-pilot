"""Local-first Job Application Automation Platform."""

from __future__ import annotations

import os
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = APP_ROOT.parent


def resolve_kb_root() -> Path:
    """Resolve active KB directory: APPLY_PILOT_KB_DIR -> candidate-intelligence -> example template."""
    env_dir = os.environ.get("APPLY_PILOT_KB_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    private_dir = WORKSPACE_ROOT / "candidate-intelligence"
    if private_dir.exists():
        return private_dir
    return WORKSPACE_ROOT / "candidate-intelligence.example"


KB_ROOT = resolve_kb_root()
DATA_DIR = APP_ROOT / "data"
DB_PATH = DATA_DIR / "applications.db"
PACKETS_DIR = DATA_DIR / "packets"
SCREENSHOTS_DIR = DATA_DIR / "screenshots"
CONFIG_PATH = APP_ROOT / "config" / "discovery_sources.yaml"

__all__ = [
    "APP_ROOT",
    "WORKSPACE_ROOT",
    "KB_ROOT",
    "DATA_DIR",
    "DB_PATH",
    "PACKETS_DIR",
    "SCREENSHOTS_DIR",
    "CONFIG_PATH",
    "resolve_kb_root",
]
