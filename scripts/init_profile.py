"""Initialize a private local candidate-intelligence/ workspace from the example template."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_DIR = REPO_ROOT / "candidate-intelligence.example"
TARGET_DIR = REPO_ROOT / "candidate-intelligence"


def main() -> int:
    if TARGET_DIR.exists():
        print(f"Already exists: {TARGET_DIR}")
        print("Remove or rename it first if you want to re-initialize from the example template.")
        return 1

    if not EXAMPLE_DIR.exists():
        print(f"Missing template directory: {EXAMPLE_DIR}")
        return 1

    shutil.copytree(EXAMPLE_DIR, TARGET_DIR)
    print(f"Created private profile directory: {TARGET_DIR}")

    sys.path.insert(0, str(REPO_ROOT))
    from kb.index import build_index  # noqa: E402

    db_path = TARGET_DIR / "index" / "knowledge_base.db"
    stats = build_index(kb_root=TARGET_DIR, db_path=db_path)
    print(f"Built local FTS5 index at {db_path} ({stats})")
    print("\nNext steps:")
    print("  1. Place your main resume PDF at candidate-intelligence/inputs/resumes/resume.pdf")
    print("     (or update resume_filename in candidate-intelligence/profile/personal-details.yaml).")
    print("  2. Edit candidate-intelligence/profile/*.yaml with your details, links, and drafting highlights.")
    print("  3. Add restricted client/NDA terms to candidate-intelligence/profile/confidentiality.yaml.")
    print("  4. Review candidate-intelligence/profile/qualification-gate.yaml and set candidate_reviewed_and_approved: true.")
    print("  5. Start the dashboard: cd job-automation && python -m job_automation.cli serve --port 8765")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
