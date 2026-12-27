"""Generic secret, PII, and custom block-term audit scanner for repository hygiene."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".pytest_tmp", "node_modules", "data"}
SKIP_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".ico", ".woff", ".woff2", ".pyc", ".db"}

BUILTIN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
]


def _iter_files(root: Path):
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.suffix.lower() in SKIP_EXTS:
            continue
        yield p


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit a repository directory for secrets and blocked terms.")
    parser.add_argument("root", nargs="?", default=".", help="Root directory to scan (default: .)")
    parser.add_argument("--block", action="append", default=[], help="Case-insensitive regex/term to block")
    parser.add_argument("--block-file", type=Path, help="File with one case-insensitive term/regex per line")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    patterns = list(BUILTIN_PATTERNS)

    terms = list(args.block)
    if args.block_file and args.block_file.exists():
        for line in args.block_file.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                terms.append(s)

    for term in terms:
        patterns.append((f"blocked:{term}", re.compile(re.escape(term), re.IGNORECASE)))

    findings: list[tuple[Path, int, str, str]] = []
    for path in _iter_files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, pat in patterns:
                m = pat.search(line)
                if m:
                    findings.append((path.relative_to(root), lineno, label, line.strip()[:120]))

    if findings:
        print(f"AUDIT FAILED: {len(findings)} finding(s)")
        for rel, lineno, label, snippet in findings[:100]:
            print(f"  {rel}:{lineno} [{label}] {snippet}")
        if len(findings) > 100:
            print(f"  ... and {len(findings) - 100} more")
        return 1

    print(f"AUDIT PASSED: 0 findings under {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
