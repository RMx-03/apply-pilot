"""Candidate Intelligence & Professional Knowledge Base package."""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def resolve_kb_root() -> Path:
    """Resolve the active KB root: env var -> private candidate-intelligence -> example template."""
    env_dir = os.environ.get("APPLY_PILOT_KB_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    private_dir = REPO_ROOT / "candidate-intelligence"
    if private_dir.exists():
        return private_dir
    return REPO_ROOT / "candidate-intelligence.example"


KB_ROOT = resolve_kb_root()
DB_PATH = KB_ROOT / "index" / "knowledge_base.db"
SYNC_STATE_PATH = KB_ROOT / "index" / "sync_state.json"

__all__ = ["REPO_ROOT", "KB_ROOT", "DB_PATH", "SYNC_STATE_PATH", "resolve_kb_root"]
