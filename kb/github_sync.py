"""Incremental read-only GitHub synchronization via authorized gh CLI token."""

from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from kb import KB_ROOT
from kb.ingest import load_sync_state, save_sync_state


def _load_github_identities(kb_root: Path) -> tuple[set[str], tuple[str, ...], tuple[str, ...]]:
    """Load commit author identities dynamically from profile/personal-details.yaml."""
    path = kb_root / "profile" / "personal-details.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    data = data or {}
    idents = data.get("github_identities") or {}
    logins = {str(x).strip().lower() for x in (idents.get("logins") or []) if str(x).strip()}
    name_hints = tuple(str(x).strip().lower() for x in (idents.get("name_hints") or []) if str(x).strip())
    email_hints = tuple(str(x).strip().lower() for x in (idents.get("email_hints") or []) if str(x).strip())

    if not logins:
        gh_url = str((data.get("links") or {}).get("github") or "").strip().rstrip("/")
        if "/" in gh_url:
            logins.add(gh_url.rsplit("/", 1)[-1].lower())
    if not name_hints and data.get("full_name"):
        name_hints = (str(data["full_name"]).strip().lower(),)
    if not email_hints and (data.get("contact") or {}).get("email"):
        email_hints = (str(data["contact"]["email"]).strip().lower(),)
    return logins, name_hints, email_hints


def _get_token() -> str:
    return subprocess.check_output(["gh", "auth", "token"], text=True).strip()


def _api_get(path: str, token: str) -> Any:
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": "ApplyPilot-KB-RO",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read())


def _is_candidate_commit(
    commit: dict[str, Any],
    *,
    logins: set[str],
    name_hints: tuple[str, ...],
    email_hints: tuple[str, ...],
) -> bool:
    login = ((commit.get("author") or {}).get("login") or "").lower()
    if login and login in logins:
        return True
    ca = (commit.get("commit") or {}).get("author") or {}
    name = (ca.get("name") or "").lower()
    email = (ca.get("email") or "").lower()
    return any(h in email for h in email_hints) or any(h in name for h in name_hints)


def sync_github_incremental(
    kb_root: Path = KB_ROOT,
    state_path: Path | None = None,
    max_repos_to_inspect: int = 120,
) -> dict[str, Any]:
    """Read-only incremental GitHub sync: detects new/pushed repos and updates only changed ones."""
    token = _get_token()
    logins, name_hints, email_hints = _load_github_identities(kb_root)
    state_file = state_path or (kb_root / "index" / "sync_state.json")
    state = load_sync_state(state_file)
    prev_repos: dict[str, Any] = state.setdefault("github_repos", {})

    all_repos: dict[str, dict[str, Any]] = {}
    page = 1
    while True:
        chunk = _api_get(
            f"/user/repos?affiliation=owner,collaborator,organization_member&sort=pushed&per_page=100&page={page}",
            token,
        )
        if not chunk:
            break
        for r in chunk:
            all_repos[r["full_name"]] = r
        if len(chunk) < 100 or len(all_repos) >= max_repos_to_inspect:
            break
        page += 1

    added, updated, unchanged = [], [], []
    for full_name, r in all_repos.items():
        pushed_at = r.get("pushed_at") or ""
        prev = prev_repos.get(full_name)
        if prev and prev.get("pushed_at") == pushed_at:
            unchanged.append(full_name)
            continue

        branch = r.get("default_branch") or "main"
        candidate_commits = 0
        sampled_commits = 0
        try:
            commits = _api_get(
                f"/repos/{full_name}/commits?sha={urllib.parse.quote(branch)}&per_page=100",
                token,
            )
            if isinstance(commits, list):
                sampled_commits = len(commits)
                candidate_commits = sum(
                    1
                    for c in commits
                    if _is_candidate_commit(
                        c,
                        logins=logins,
                        name_hints=name_hints,
                        email_hints=email_hints,
                    )
                )
        except urllib.error.HTTPError:
            pass

        prev_repos[full_name] = {
            "pushed_at": pushed_at,
            "private": r.get("private"),
            "language": r.get("language"),
            "default_branch": branch,
            "candidate_commits_recent_100": candidate_commits,
            "sampled_commits": sampled_commits,
            "synced_at": datetime.now(timezone.utc).isoformat(),
        }
        if prev is None:
            added.append(full_name)
        else:
            updated.append(full_name)

    summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "total_accessible": len(all_repos),
        "added": added,
        "updated": updated,
        "unchanged_count": len(unchanged),
    }
    state.setdefault("history", []).append({"type": "sync_github", **summary})
    save_sync_state(state, state_file)
    return summary
