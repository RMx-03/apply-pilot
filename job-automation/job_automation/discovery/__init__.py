"""Unified multi-channel job discovery runner."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from job_automation import CONFIG_PATH
from job_automation.db import ApplicationDB
from job_automation.discovery.ats_boards import discover_ats_boards
from job_automation.discovery.gmail_intake import discover_gmail_intake
from job_automation.discovery.interactive_boards import list_interactive_boards
from job_automation.discovery.remote_apis import discover_remote_apis
from job_automation.kb_bridge import CandidateKB
from job_automation.scoring import evaluate_job


def load_discovery_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def run_discovery(
    db: ApplicationDB,
    kb: CandidateKB,
    *,
    channels: list[str] | None = None,
    config_path: Path = CONFIG_PATH,
) -> dict[str, Any]:
    """Run selected discovery channels, upsert deduplicated jobs, and score immediately."""
    cfg = load_discovery_config(config_path)
    selected = set(channels or ["remote_apis", "ats_boards", "gmail"])
    summary: dict[str, Any] = {"channels": {}, "total_discovered": 0, "total_new": 0, "errors": []}

    runners = []
    if "remote_apis" in selected:
        runners.append(("remote_apis", discover_remote_apis))
    if "ats_boards" in selected:
        runners.append(("ats_boards", discover_ats_boards))
    if "gmail" in selected:
        runners.append(("gmail", discover_gmail_intake))

    for ch_name, fn in runners:
        jobs_found, errs = fn(cfg)
        new_count = 0
        eligible_count = 0
        for item in jobs_found:
            job_rec, is_new = db.upsert_job(**item)
            if is_new:
                new_count += 1
            ev = evaluate_job(kb, job_rec)
            db.update_score(
                job_rec["job_id"],
                score=ev["compatibility_score"],
                role_profile=ev["recommended_role_profile"],
                policy_eligible=ev["policy_eligible"],
                policy_reasons=ev["policy_reasons"],
                match_report=ev["match_report"],
                comp_recommendation=ev["comp_recommendation"],
                remote_type=ev["remote_type"],
            )
            if ev["policy_eligible"]:
                eligible_count += 1

        db.record_discovery_run(ch_name, len(jobs_found), new_count, notes="; ".join(errs)[:400])
        summary["channels"][ch_name] = {
            "discovered": len(jobs_found),
            "new": new_count,
            "eligible": eligible_count,
            "errors": errs,
        }
        summary["total_discovered"] += len(jobs_found)
        summary["total_new"] += new_count
        summary["errors"].extend(errs)

    if "interactive" in selected:
        summary["interactive_boards"] = list_interactive_boards(cfg)

    return summary
