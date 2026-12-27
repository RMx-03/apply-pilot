# Job Automation Engine

Core FastAPI dashboard, job scoring, packet generation, Playwright ATS filler, direct email outreach, and Gmail reply tracker for [Apply Pilot](../README.md).

## CLI Usage

```bash
python -m job_automation.cli discover --channels remote_apis ats_boards
python -m job_automation.cli list --eligible-only
python -m job_automation.cli prepare <job_id>
python -m job_automation.cli prefill <job_id> --headless
python -m job_automation.cli serve --host 127.0.0.1 --port 8765
```

## Environment Variables

- `APPLY_PILOT_KB_DIR`: Override path to candidate KB directory (defaults to `../candidate-intelligence/` if present, else `../candidate-intelligence.example/`).
- `JOB_AUTOMATION_RESUME_PDF`: Explicit path to the résumé PDF to attach and score against.
- `APPLY_PILOT_EMAIL`: Optional sender address excluded from bounce recipient extraction.
