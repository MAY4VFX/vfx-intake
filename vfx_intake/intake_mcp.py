#!/usr/bin/env python3
"""intake as a stdio MCP server for Hermes: open matters and show findings without the terminal.

Why: in webhook sessions nobody can answer /approve, and the terminal scanner escalates any command whose
arguments mix Cyrillic and ASCII (the JSON of findings always does). write_file + `show --file` avoided that, but
Hermes sometimes loses its file tools after a restart. An MCP call carries the JSON as a structured argument —
no command line, no scanner, no file.

Same journal and rules as `intake.py` (imported, not duplicated). Env: INTAKE_LOG_DIR, INTAKE_HOME (profile).
"""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

from vfx_intake import intake

GATE_EVENT_TYPES = ("gate.task.created", "gate.task.review", "gate.task.stopped", "gate.task.closed", "gate.task.taken")
DECIDE_EVENTS = ("taken", "merged", "declined", "snoozed", "kept", "done", "stopped")

try:  # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

server = _Server("intake")


def _journal(name: str | None) -> None:
    intake.JOURNAL = intake._journal_name(name) if name else None


@server.tool()
def profile() -> dict:
    """The owner's intake profile ($INTAKE_HOME/profile.md): {ok, name, aliases, usernames, role, gate_repos, target,
    source (bus|poll), sources, chat_folders, shows, body} — body holds the owner's own rules («Что для меня находка», «Что игнорировать», «Примеры»).
    {ok: false, error: "intake not configured: no profile"} — stop and ask for intake-onboard."""
    try:
        return intake.cmd_profile()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


@server.tool()
def save_profile(text: str) -> dict:
    """Write the owner's profile ($INTAKE_HOME/profile.md) — the whole file: frontmatter + body (intake-onboard).
    Checked first: the result is what profile() will return; ok: false → nothing written, the old profile stays."""
    try:
        return intake.save_profile(text)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _safe(fn, *args, **kw) -> dict:
    try:
        return fn(*args, **kw)
    except Exception as e:  # noqa: BLE001 — report, never crash the server
        return {"ok": False, "errors": [str(e)]}


@server.tool()
def cursor_get(source: str) -> dict:
    """Poll mode: the lower bound of the next read of `source` — {ok, source, value, at}; value null = never read
    (start from the first-run window). source: `chats:<folder>`, `meetings`, `mail`."""
    return _safe(intake.cursor_get, source)


@server.tool()
def cursor_set(source: str, value: str, expect: str | None = None) -> dict:
    """Poll mode: move the cursor of `source` to `value` (the newest processed item time) — ONLY after show_findings
    succeeded. expect — compare-and-set with the value you read ("" = it was null); mismatch → error, nothing moves."""
    return _safe(intake.cursor_set, source, value, expect)


@server.tool()
def cursor_reset(source: str) -> dict:
    """Poll mode: forget the cursor of `source` (only on the human's request); the seen-set stays."""
    return _safe(intake.cursor_reset, source)


@server.tool()
def seen_filter(source: str, ids: list[str | int]) -> dict:
    """Poll mode: of the item ids just read (with the overlap window), those not processed yet -> {ok, source, ids}."""
    return _safe(intake.seen_filter, source, ids)


@server.tool()
def seen_add(source: str, ids: list[str | int]) -> dict:
    """Poll mode: mark item ids of `source` processed — after show_findings ok, before cursor_set."""
    return _safe(intake.seen_add, source, ids)


@server.tool()
def get_finding(show: str, batch: str, no: int, journal: str | None = None) -> dict:
    """A finding by its batch number and line («№17.2» → batch "17", no 2; batch "last" — the latest batch):
    {ok, id, title, quote, source, entities, zone, state, updates, …}. journal — only for a dry run."""
    def run():
        _journal(journal)
        return intake.cmd_get(show, str(batch), int(no))
    return _safe(run)


@server.tool()
def decide(show: str, id: str, event: str, task: str | None = None, into: str | None = None,  # noqa: A002
           reason: str | None = None, until: str | None = None, comment: str | None = None,
           journal: str | None = None) -> dict:
    """The owner's decision on a finding: event taken | merged | declined | snoozed | kept | done | stopped.
    taken → task (owner/<SHOW>-gate#N or memory:<id>); merged → into; declined → reason; snoozed → until YYYY-MM-DD.
    -> {ok, event} — event: intake.finding.closed to publish on the bus (if you have one) or null."""
    if event not in DECIDE_EVENTS:
        return {"ok": False, "errors": [f"event must be one of {', '.join(DECIDE_EVENTS)}"]}
    def run():
        _journal(journal)
        return intake.cmd_decide(SimpleNamespace(show=show, id=id, event=event, task=task, into=into, reason=reason,
                                                 until=until, comment=comment))
    return _safe(run)


@server.tool()
def gate_event(type: str, show: str, issue: str, url: str, title: str, entities: list[str] | None = None,  # noqa: A002
               zone: str | None = None, auto: bool = False, requested_by: str | None = None, note: str | None = None,
               finding: str | None = None, ref: str | None = None) -> dict:
    """A gate.task.* event for the bus -> {ok, type, data}; publish it with bus publish_event (no bus — skip).
    type: gate.task.created | review | stopped | closed | taken (taken needs finding and ref «№17.3»)."""
    def run():
        if type not in GATE_EVENT_TYPES:
            raise ValueError(f"type must be one of {', '.join(GATE_EVENT_TYPES)}")
        return {"ok": True, **intake.gate_event(type, show=show, issue=issue, url=url, title=title,
                                                entities=[e for e in (entities or []) if e], zone=zone, auto=auto,
                                                requested_by=requested_by, note=note, finding=finding, ref=ref)}
    return _safe(run)


@server.tool()
def due(show: str, date: str | None = None, render: bool = False, journal: str | None = None) -> dict:
    """Snoozed findings whose date has come (date YYYY-MM-DD, default today in INTAKE_TZ) -> {items};
    render=true adds `text`. journal — only for a dry run."""
    def run():
        _journal(journal)
        day = date or intake.today()
        res = intake.cmd_due(show, day)
        if render:
            res = {**res, "count": len(res["items"]), "text": intake.render_due(show, res["items"])}
        return {"ok": True, **res}
    return _safe(run)


@server.tool()
def stats(show: str, since: str | None = None, journal: str | None = None) -> dict:
    """Journal statistics: by_event, declined_reasons, by_rev, auto (intake-journal). journal — only for a dry run."""
    def run():
        _journal(journal)
        return {"ok": True, **intake.cmd_stats(show, since)}
    return _safe(run)


@server.tool()
def open_matters(show: str, render: bool = False, journal: str | None = None) -> dict:
    """Open matters of a show (start of every extract run). render=true returns only `text` («покажи актуальное»):
    each live matter as its «Находки» card plus the latest state — send it to the owner as is.
    journal — only for a dry run (event data.dry_run)."""
    try:
        _journal(journal)
        if render:  # text only: with the full list the result passed Hermes' 50K spill limit → the agent read the file via python
            items = intake.open_matters_full(show)
            return {"ok": True, "count": len(items), "text": intake.render_open(show, items)}
        return intake.cmd_open(show)
    except Exception as e:  # noqa: BLE001 — report, never crash the server
        return {"ok": False, "errors": [str(e)]}


@server.tool()
def show_findings(payload: dict, journal: str | None = None) -> dict:
    """Record a run's findings / updates / resolved / duplicates and get the owner text — the same JSON object
    `intake.py show` takes (show, rev, source_label, zones, findings, updates, resolved, duplicates).
    journal — only for a dry run (event data.dry_run)."""
    try:
        _journal(journal)
        return intake.cmd_show(payload)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "errors": [str(e)]}


@server.tool()
def gate_events(show: str, events: list[dict], journal: str | None = None) -> dict:
    """Events gate.task.* and intake.finding.closed from a journal-route call -> findings journal; return
    followups.events to the bus. events — the `events[]` of the call (each with type and data).
    journal — only for a dry run (then the result carries dry_followups instead)."""
    try:
        _journal(journal)
        return intake.cmd_gate_sync(show, events)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "errors": [str(e)]}


@server.tool()
def comment_issue(issue: str, body: str) -> dict:
    """Post the comment from `followups.comments` to its gate issue. issue — fully qualified owner/<show>-gate#N
    (only repos in the profile's gate_repos or env INTAKE_GATE_REPOS), body — the ready text from the comment, up to 4000 chars."""
    req = intake.comment_request(issue, body)
    if not req["ok"]:
        return req
    try:
        p = subprocess.run(["gh", "issue", "comment", req["number"], "-R", req["repo"], "--body-file", "-"],
                           input=req["body"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "errors": [str(e)]}
    if p.returncode != 0:
        return {"ok": False, "errors": [(p.stderr or p.stdout or f"gh exit {p.returncode}").strip()]}
    return {"ok": True}


def main() -> None:
    """Entry point `vfx-intake-mcp`: the MCP server over stdio."""
    server.run()


if __name__ == "__main__":
    main()
