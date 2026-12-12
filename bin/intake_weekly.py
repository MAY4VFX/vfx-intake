#!/usr/bin/env python3
"""Weekly intake upkeep for a Hermes no-agent cron job (stdout is delivered to the owner verbatim; empty = silent).

1. archive: matters closed 30+ days ago leave the live journal for <SHOW>.archive-<YYYY-MM>.jsonl;
2. stale: open matters silent for 14+ days → one «закрой / оставь» question (never closed silently).

Hermes runs scripts from ~/.hermes/scripts/: there lives a one-line wrapper that runpy-runs this file, so the logic
stays in the repo and updates with INTAKE_REV.
Env: INTAKE_SHOWS (comma-separated, default DEMO), INTAKE_LOG_DIR.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intake  # noqa: E402

for show in [s.strip() for s in (os.environ.get("INTAKE_SHOWS") or "DEMO").split(",") if s.strip()]:
    intake.cmd_archive(show, 30)
    text = intake.render_stale(show, intake.cmd_stale(show, 14)["items"])
    if text != "[SILENT]":
        print(text)
