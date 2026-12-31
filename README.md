# Apply Pilot

Local-first AI job application automation powered by an evidence-backed candidate knowledge base, Playwright ATS form filling, direct email outreach, and Gmail reply tracking.

> **Privacy by design:** Your personal details, résumé PDF, client/NDA blocklists, SQLite databases, screenshots, and generated application packets stay strictly local and gitignored inside `candidate-intelligence/` and `job-automation/data/`. The repository ships only with a fictional template (`candidate-intelligence.example/`).

## Features

- **Evidence-backed Knowledge Base (`kb/`)**: Local SQLite FTS5 indexing over your profile, projects, verified claims, interview stories, and screening answer bank. Includes read-only incremental GitHub sync (`kb/github_sync.py`) and user-defined confidentiality screening (`profile/confidentiality.yaml`).
- **Policy Gates & Résumé-Fit Scoring**: Hard filters for remote-only / location eligibility, YoE bounds, preferred role families, 1-role-per-organization deduplication, dynamic compensation calibration, and exact skill-match scoring against your untouched PDF résumé.
- **Anti-AI-Slop Writing Engine (`human_writer.py`, `outreach_writer.py`, `packets.py`)**: Synthesizes concise, direct engineering cover letters, outreach emails, and screening answers pulled dynamically from your `drafting_highlights` in `personal-details.yaml`, audited for AI clichés and confidential leaks.
- **Playwright ATS Pre-Filler & Auto-Submitter (`ats_filler.py`)**: Supports Manatal, Teamtailor, Breezy HR, Recruitee, Lever, PyjamaHR, and generic forms, with CAPTCHA/email-code skip guards, multilingual field mappings, and mandatory-only education disclosure.
- **Direct Email Outreach & Reply Tracking**: Discovers hiring posts from remote/community sources, drafts varied plain-text emails with your résumé attached, retries transient Gmail per-minute quota bursts, separates rejections/auto-replies/wrong-contact redirects from human replies, and supports one-click rerouting to alternate hiring emails.
- **FastAPI Dashboard (`web.py`)**: Clean local web UI with pooled portal + outreach funnel statistics (`GET /api/overview`), daily flow charts, follow-up action completion tracking (auto-detected from Sent replies and assessment vendor confirmations, plus manual Mark Done/Undo), outreach queues, and pending clarification questions.

## Quickstart

### 1. Install dependencies

```bash
python -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ./job-automation
playwright install chromium
```

### 2. Initialize your private profile

```bash
python scripts/init_profile.py
```

This copies `candidate-intelligence.example/` to a gitignored `candidate-intelligence/` folder and builds the local FTS5 index. Then:

1. Place your résumé PDF at `candidate-intelligence/inputs/resumes/resume.pdf` (or set `resume_filename` in `personal-details.yaml`, or `JOB_AUTOMATION_RESUME_PDF`).
2. Edit `candidate-intelligence/profile/*.yaml` with your real background, links, compensation bands, and `drafting_highlights`.
3. Add restricted client/NDA names and private repo prefixes to `candidate-intelligence/profile/confidentiality.yaml`.
4. Review `candidate-intelligence/profile/qualification-gate.yaml` and set `candidate_reviewed_and_approved: true`.

### 3. Run the dashboard

```bash
cd job-automation
python -m job_automation.cli serve --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/`.

### Optional: Gmail integration

Direct email outreach and reply tracking invoke the `gmail` CLI if installed and authenticated on your `PATH`. You can optionally set `APPLY_PILOT_EMAIL` to exclude your own address during bounce parsing, and `APPLY_PILOT_KB_DIR` to point to a custom KB directory.

## Running tests

Tests run entirely against synthetic fixture data and the fictional `candidate-intelligence.example/` profile:

```bash
python -m pytest job-automation/tests -v
```

## Repository Hygiene Audit

Before publishing forks or changes, scan your working tree for secrets or restricted personal terms:

```bash
python scripts/pii_audit.py . --block "your-private-client" --block "your-phone"
```

## License

MIT License — see [LICENSE](LICENSE).

## Disclaimer

Apply Pilot is provided for personal job-search assistance. Always comply with each platform's terms of service, rate limits, and anti-automation policies, and verify claims in your local knowledge base before enabling auto-submission.
