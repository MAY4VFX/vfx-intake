#!/usr/bin/env python3
"""intake: the exact part of finding triage — ids, repeats, taken lines, DNA cards, journal, gate.task.* events.

Stdlib only (runs inside Hermes, Claude Code, Codex). JSON in on stdin where needed, JSON out on stdout.
Journal: $INTAKE_LOG_DIR/<SHOW>.jsonl (default: see log_dir()), one event per line, appended under flock.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

# ---- ported verbatim from reactive/candidates.py -------------------------------------------------

CONFIDENCE = {"high", "medium", "low"}
KINDS = {"meeting", "chat"}
CANDIDATE_KINDS = {"task", "spec", "approval"}
NATURES = {"work", "comm"}
REQUIRED = ("show", "title", "description", "zone", "confidence", "quote", "speaker", "source")


def _lines_ok(v) -> bool:
    return (isinstance(v, list) and len(v) == 2 and all(isinstance(x, int) and not isinstance(x, bool) for x in v)
            and 0 <= v[0] <= v[1])


PART_MAX = 99


def _part_ok(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= PART_MAX


def finding_id(c: dict) -> str:
    """sha256(kind:ref:L{a}-{b}[:P{part}])[:16]; without lines — from the normalized quote."""
    s = c["source"]
    lines = s.get("lines")
    if _lines_ok(lines):
        key = f'{s["kind"]}:{s["ref"]}:L{lines[0]}-{lines[1]}'
    else:
        key = f'{s["kind"]}:{s["ref"]}:' + " ".join(str(c["quote"]).split()).lower()
    if _part_ok(s.get("part")):
        key += f':P{s["part"]}'  # several findings in the same lines; absent part keeps old ids
    return hashlib.sha256(key.encode()).hexdigest()[:16]


AUTO_NEEDS = ("files", "dcc", "services")


def auto_executors(auto: dict, executors, show=None) -> list:
    """Executors (dicts) able to do what the finding needs: can ⊇ needs, and the show is theirs when `shows` is given."""
    need = set(auto.get("needs") or [])
    return [e for e in executors or [] if isinstance(e, dict) and need <= set(e.get("can") or [])
            and (show is None or "shows" not in e or show in (e.get("shows") or []))]


def auto_line(auto: dict, executors: list, show=None) -> str | None:
    """The «would be automatic» mark of a finding (observe mode: nothing runs), or None."""
    if not isinstance(auto, dict) or not auto.get("would"):
        return None
    able = auto_executors(auto, executors, show)
    if able:
        return "🤖 было бы авто (" + ", ".join(_clean(e.get("label") or e.get("id")) for e in able) + ")"
    return "🤖 было бы авто (нет исполнителя" + (": " + ", ".join(auto.get("needs") or []) if auto.get("needs") else "") + ")"


def validate(c: dict, zones: set) -> list:
    """Zone is checked only when a non-empty zones set is given; shows are not checked."""
    errs = [f"missing field: {f}" for f in REQUIRED if c.get(f) in (None, "", {}, [])]
    if errs:
        return errs
    if zones and (not isinstance(c["zone"], str) or c["zone"] not in zones):
        errs.append(f"unknown zone: {c['zone']} (allowed: {sorted(zones)})")
    if not isinstance(c["confidence"], str) or c["confidence"] not in CONFIDENCE:
        errs.append("confidence must be high|medium|low")
    if c.get("kind") is not None and (not isinstance(c["kind"], str) or c["kind"] not in CANDIDATE_KINDS):
        errs.append("kind must be task|spec|approval (default task)")
    if c.get("nature") is not None and (not isinstance(c["nature"], str) or c["nature"] not in NATURES):
        errs.append("nature must be work|comm")
    elif c.get("nature") == "comm":
        errs.append("comm is not a finding: make it an update of an open matter (notify false) or drop it")
    if len(str(c["title"])) > 120:
        errs.append("title longer than 120 chars")
    if len(str(c["quote"])) > 500:
        errs.append("quote longer than 500 chars")
    s = c["source"]
    if not isinstance(s, dict):
        return errs + ["source must be an object {kind, ref, at, url}"]
    # url is optional: basic Telegram groups and DMs have no message links — then label locates the source
    errs += [f"missing source.{f}" for f in ("kind", "ref", "at") if s.get(f) in (None, "")]
    if s.get("url") in (None, "") and s.get("label") in (None, ""):
        errs.append("source needs url or label (where to find it: chat title + date/time)")
    if s.get("kind") and (not isinstance(s["kind"], str) or s["kind"] not in KINDS):
        errs.append("source.kind must be meeting|chat")
    if s.get("url") and not str(s["url"]).startswith(("http://", "https://")):
        errs.append("source.url must be an http(s) link to the exact place")
    if s.get("lines") is not None and not _lines_ok(s["lines"]):
        errs.append("source.lines must be [start, end] ints, start <= end")
    if s.get("part") is not None and not _part_ok(s["part"]):
        errs.append(f"source.part must be an int 1..{PART_MAX} (n-th finding in the same lines)")
    au = c.get("auto")
    if au is not None and not (isinstance(au, dict) and isinstance(au.get("would"), bool)
                               and isinstance(au.get("needs", []), list)
                               and all(isinstance(n, str) and n in AUTO_NEEDS for n in au.get("needs", []))
                               and (au.get("needs") or not au["would"])):
        errs.append("auto.needs must be a subset of files|dcc|services, non-empty when would (and auto.would a bool)")
    ex = c.get("extractor")
    if ex is not None and not (isinstance(ex, dict) and isinstance(ex.get("rev"), str) and ex["rev"]):
        errs.append("extractor must be {skill, rev}")
    return errs


# Words that carry no "what/which object": verbs of preparing, quantifiers, prepositions, formats.
_STOP = {"для", "весь", "всё", "все", "вся", "полны", "полно", "форма", "виде", "вид", "ещё", "еще", "уже",
         "по", "на", "от", "до", "под", "над", "из", "про", "это", "этот", "эту", "тот", "или", "и", "в", "с", "к",
         "нужн", "надо", "чтобы"}


def _is_id(w: str) -> bool:
    """Shot/asset/version ids (sh_1040, pl_0065, v012) carry digits: compared whole, never stemmed."""
    return any(ch.isdigit() for ch in w)


def _stem(w: str) -> str:
    return w if _is_id(w) else w[:5]


def tokens(c: dict) -> frozenset:
    """Normalized content words of title + entities: the 'same object, same action' fingerprint."""
    text = " ".join([str(c.get("title") or "")] + [str(e) for e in (c.get("entities") or [])])
    words = re.findall(r"\w+", text.lower().replace("ё", "е"))
    return frozenset(_stem(w) for w in words if len(w) >= 3 and _stem(w) not in _STOP and w not in _STOP)


DUP_THRESHOLD = 0.65
DUP_WINDOW = timedelta(days=14)
LIVE = {"shown", "taken", "merged", "snoozed", "updated"}  # declined/resolved do not mute a new mention
OPEN = {"shown", "updated", "snoozed", "taken"}  # still a live matter (taken = lives on as a gate issue)


def similar(a: frozenset, b: frozenset) -> bool:
    if not a or not b:
        return False
    ids_a, ids_b = {w for w in a if _is_id(w)}, {w for w in b if _is_id(w)}
    if ids_a and ids_b and ids_a != ids_b:
        return False  # same action on another shot/asset/version is another task
    return len(a & b) / len(a | b) >= DUP_THRESHOLD


# ---- ported verbatim from reactive/digest.py (card rendering) ------------------------------------

def _sanitize(value) -> str:
    """Sanitize a field: str conversion, control char removal, whitespace collapse, 200 char cap."""
    if value is None:
        return "?"
    s = str(value)
    # Replace control characters (including \n, \r, \t) with spaces
    s = re.sub(r'[\x00-\x1f\x7f]', ' ', s)
    # Collapse runs of whitespace to single space
    s = re.sub(r'\s+', ' ', s)
    s = s.strip()
    if not s:
        return "?"
    # Cap at 200 chars
    if len(s) > 200:
        return s[:200] + "…"
    return s


def _clean(value, cap=None) -> str:
    """_sanitize for event fields: chat-derived text loses control chars/newlines; empty stays empty."""
    if value is None or str(value).strip() == "":
        return ""
    return _sanitize(value) if cap is None else re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", str(value))).strip()[:cap]


PRIORITY = {"high": "🔥 срочно", "medium": "обычная", "low": "низкая"}
NATURE = {"work": "🛠 работа", "comm": "💬 коммуникация"}
KIND = {"task": "✏️ правка", "spec": "📐 требование"}


def _fmt_at(seconds) -> str:
    try:
        t = int(seconds)
    except (TypeError, ValueError):
        return ""
    h, rem = divmod(t, 3600)
    return f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}"


def _quote(d: dict, cap: int = 160) -> str:
    q = _sanitize(d.get("quote"))
    if q == "?":
        return ""
    return "«" + (q[:cap].rstrip() + "…" if len(q) > cap else q) + "»"


def _where(d: dict, markdown: bool) -> str:
    """Human locator of the source + link where Telegram/OT can open it."""
    src = d.get("source") if isinstance(d.get("source"), dict) else {}
    label = _sanitize(src.get("label"))
    if label == "?":
        label = "созвон" if src.get("kind") == "meeting" else "чат"
    if src.get("kind") == "meeting" and _fmt_at(src.get("at")):
        label += f" · {_fmt_at(src.get('at'))}"
    raw = src.get("url")
    url = re.sub(r"[\s()\[\]<>]", "", str(raw)) if raw else "?"  # never truncate a link: a cut URL is a dead link
    if len(url) > 2000:  # absurd link: show where, drop the link rather than blow the digest cap
        url = "?"
    if url == "?" or not url.startswith(("http://", "https://")):
        return label + (" · ссылки нет (обычная группа)" if src.get("kind") == "chat" else "")
    return f"{label} · [открыть]({url})" if markdown else f"{label} · {url}"


def _who(d: dict) -> str:
    by = _sanitize(d.get("requested_by"))
    to = _sanitize(d.get("assignee"))
    if by == "?":
        by = _sanitize(d.get("speaker"))
    if to != "?" and by == to:
        return "взял(ся) сам"
    return f"от {by}" + (f" → {to}" if to != "?" else "")


def _norm(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text.lower().replace("ё", "е")).strip()


def _details(d: dict) -> str:
    """description (what exactly + why) unless it only repeats the title."""
    desc = _sanitize(d.get("description"))
    if desc == "?":
        return ""
    title = _norm(_sanitize(d.get("title")))
    nd = _norm(desc)
    if not nd or nd == title or nd in title:
        return ""
    return desc


def _card(d: dict, markdown: bool, auto: str | None = None) -> list:
    """Title line + indented detail lines of a candidate."""
    mark = "❓шоу? " if d.get("show") == "unknown" else ""
    meta = [PRIORITY.get(d.get("confidence"), _sanitize(d.get("confidence"))),
            KIND.get(d.get("kind") or "task", ""),
            NATURE.get(d.get("nature"), NATURE["work"]), _sanitize(d.get("zone"))]
    if d.get("due"):
        meta.append(f"срок {_sanitize(d.get('due'))}")
    lines = [mark + _sanitize(d.get("title")),
             "   " + " · ".join(m for m in meta if m and m != "?"),
             "   👤 " + _who(d)]
    if auto:
        lines.append("   " + auto)
    if d.get("duplicate_of"):
        lines.append("   🔁 обновление задачи " + _sanitize(d.get("duplicate_of")) + " — не новая")
    why = _details(d)
    if why:
        lines.append("   📝 " + why)
    q = _quote(d)
    if q:
        lines.append("   " + q)
    lines.append("   📍 " + _where(d, markdown))
    return lines


def _order(d: dict) -> tuple:
    return (d.get("nature") == "comm", {"high": 0, "medium": 1}.get(d.get("confidence"), 2))


# ---- journal -------------------------------------------------------------------------------------

JOURNAL = None  # --journal NAME: a separate dry-run journal <SHOW>.NAME.jsonl (replays that must not touch live state)


# Default data dirs, the same for the CLI and the MCP server: env first; else the MAY4VFX Hermes layout if this machine
# has it (tenants deployed before the module defaulted there and do not all set the env); else ~/.vfx-intake.
LEGACY_HOME = "/opt/data/intake"
LEGACY_LOG_DIR = "/opt/data/extract-log"


def home_dir() -> str:
    if os.environ.get("INTAKE_HOME"):
        return os.environ["INTAKE_HOME"]
    if os.path.isdir(LEGACY_HOME) or os.path.isdir(LEGACY_LOG_DIR):
        return LEGACY_HOME
    return os.path.join(os.path.expanduser("~"), ".vfx-intake")


def log_dir() -> str:
    if os.environ.get("INTAKE_LOG_DIR"):
        return os.environ["INTAKE_LOG_DIR"]
    if os.path.isdir(LEGACY_LOG_DIR) or os.path.isdir(LEGACY_HOME):
        return LEGACY_LOG_DIR
    return os.path.join(os.path.expanduser("~"), ".vfx-intake", "log")


def log_path(show: str) -> str:
    d = log_dir()
    os.makedirs(d, exist_ok=True)
    tail = f".{JOURNAL}" if JOURNAL else ""
    return os.path.join(d, f"{re.sub(r'[^A-Za-z0-9_-]', '_', show)}{tail}.jsonl")


@contextmanager
def locked(show: str):
    """Exclusive lock for the whole read-check-append (parallel extract runs)."""
    with open(log_path(show) + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def read_log(show: str) -> list:
    try:
        with open(log_path(show), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for ln in lines:
        try:
            row = json.loads(ln)
        except ValueError:
            continue  # torn write: skip, never crash
        if isinstance(row, dict):
            out.append(row)
    return out


def append(show: str, rows: list) -> None:
    with open(log_path(show), "a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _latest(rows: list) -> dict:
    """finding id -> its shown record with 'last' = latest event name."""
    shown, last, link, ups = {}, {}, {}, {}
    for r in rows:
        fid = r.get("finding")
        if not fid:
            continue
        if r.get("event") == "shown":
            shown[fid] = r
        elif r.get("event") in ("taken", "merged"):
            link[fid] = {k: r[k] for k in ("task", "into") if r.get(k)}
        if r.get("event") == "updated":
            ups.setdefault(fid, []).append({k: r.get(k) for k in ("at", "note", "quote", "by", "source", "notify", "why")})
        if r.get("event") in ("duplicate", "kept"):
            continue  # a duplicate sighting / «оставь» on a silent matter does not change the matter's state
        if r.get("event") == "updated" and last.get(fid) == "taken":
            continue  # an update of a taken matter keeps it «taken» (it lives on in gate)
        last[fid] = r.get("event")
    return {k: {**v, **link.get(k, {}), "updates": ups.get(k, []), "last": last.get(k, "shown")}
            for k, v in shown.items()}


def _norm_quote(q) -> str:
    """Quote for same-source comparison: no list numbering («1)», «4.»), punctuation, case, extra spaces."""
    s = re.sub(r"(^|\s)\d{1,2}[).]\s*", " ", str(q or "").lower().replace("ё", "е"))
    return " ".join(re.findall(r"\w+", s))


def _same_source_repeat(c: dict, other: dict) -> bool:
    """Same message(s) of the same source and the same quoted words — a repeat whatever source.part says."""
    a, b = c.get("source") or {}, other.get("source") or {}
    if (a.get("kind"), a.get("ref")) != (b.get("kind"), b.get("ref")):
        return False
    qa, qb = _norm_quote(c.get("quote")), _norm_quote(other.get("quote"))
    if not (qa and qb and (qa in qb or qb in qa)):
        return False
    la, lb = a.get("lines"), b.get("lines")
    if _lines_ok(la) and _lines_ok(lb) and la[0] <= lb[1] and lb[0] <= la[1]:
        return True
    # a re-post / copy of the same text elsewhere in the same chat (topic root + copy, «ЗАДАЧА ВИСИТ» re-paste):
    # only for substantial quotes, so a short common phrase never merges two different requests
    return min(len(qa), len(qb)) >= 40


def check(c: dict, known: dict, now: datetime) -> tuple:
    """('new'|'repeat'|'lines_taken'|'similar', matched shown-record)."""
    fid = finding_id(c)
    mine = tokens(c)
    if fid in known:
        other = known[fid]
        return ("repeat", other) if (mine == tokens(other) or similar(mine, tokens(other))) else ("lines_taken", other)
    for other in known.values():
        if _same_source_repeat(c, other):
            return "repeat", other
    since = (now - DUP_WINDOW).strftime("%Y-%m-%dT%H:%M:%SZ")
    for other in known.values():
        if other["last"] in LIVE and other.get("at", "") >= since and similar(mine, tokens(other)):
            return "similar", other
    return "new", None


def _ref(m: dict, batch: int, nos: dict) -> str:
    if m.get("batch") is None and m.get("finding") in nos:  # earlier finding of this same call
        return f"находка №{batch}.{nos[m['finding']]}"
    return f"находка №{m.get('batch')}.{m.get('no')}"


def _matter_ref(m: dict) -> str:
    """How the owner knows a matter: its gate task, else «№batch.no»."""
    return m.get("task") or m.get("into") or f"№{m.get('batch')}.{m.get('no')}"


# ---- profile: whose findings these are -----------------------------------------------------------
# $INTAKE_HOME/profile.md — frontmatter (name, aliases, usernames, role, gate_repos, target, source, sources,
# chat_folders, shows) + free-text body
# («Что для меня находка», «Что игнорировать», «Примеры»). One profile per tenant; nobody is the default owner.

NOT_CONFIGURED = "intake not configured: no profile"
PROFILE_LISTS = ("aliases", "usernames", "gate_repos", "sources", "chat_folders", "shows")
TARGETS = ("gate", "memory")
SOURCES = ("bus", "poll")          # bus — the bus wakes the agent with events; poll — the agent reads on its schedule
POLL_SOURCES = ("chats", "meetings", "mail")
PROFILE_KEYS = ("name", "aliases", "usernames", "role", "gate_repos", "target", "source", "sources", "chat_folders",
                "shows", "poll_overlap_hours", "body")
OVERLAP_DEFAULT = 24     # poll re-reads this many hours before the cursor: late items still arrive, seen-set drops repeats
# who the profile is about and where its work goes — onboarding sets them, other skills must not drift them
LOCKED_KEYS = ("name", "usernames", "aliases", "gate_repos", "target", "source")
BACKUPS_KEEP = 5


def _scalar(v: str) -> str:
    """A quoted value keeps everything inside the quotes (`"A #1"`); an unquoted one loses its ` #` comment."""
    v = v.strip()
    if v[:1] in ("\"", "'"):
        end = v.find(v[0], 1)
        if end > 0:
            return v[1:end]
    return re.sub(r"\s+#.*$", "", v).strip()


def _items(v: str) -> list:
    """`[a, "b #c"]  # comment` -> ['a', 'b #c']: commas and the closing bracket outside quotes."""
    out, cur, q = [], "", None
    for ch in v.strip()[1:]:
        if q:
            cur += ch
            q = None if ch == q else q
        elif ch in "\"'":
            cur, q = cur + ch, ch
        elif ch in ",]":
            if cur.strip():
                out.append(_scalar(cur))
            cur = ""
            if ch == "]":
                break
        else:
            cur += ch
    return out


def _frontmatter(text: str) -> tuple[dict, str]:
    """Tiny YAML subset: `key: value`, `key: [a, b]`, block lists `  - a`. -> (fields, body)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text.strip()
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return {}, text.strip()
    out, key = {}, None
    for raw in lines[1:end]:
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s*-\s*(.*)$", line)
        if item and key is not None:
            if not isinstance(out.get(key), list):
                out[key] = []
            out[key].append(_scalar(item.group(1)))
            continue
        kv = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if not kv:
            continue
        key, v = kv.group(1), kv.group(2).strip()
        out[key] = _items(v) if v.startswith("[") else _scalar(v)
    return out, "\n".join(lines[end + 1:]).strip()


def profile_path() -> str:
    return os.path.join(home_dir(), "profile.md")


def _profile_from_text(text: str) -> dict:
    fm, body = _frontmatter(text)
    p = {k: (v if isinstance(v, str) else "") for k, v in fm.items() if k not in PROFILE_LISTS}
    for k in PROFILE_LISTS:
        v = fm.get(k)
        p[k] = [x for x in (v if isinstance(v, list) else [v] if v else []) if x]
    p["usernames"] = [u.lstrip("@") for u in p["usernames"]]
    p["target"] = p.get("target") or "gate"
    p["source"] = p.get("source") or "bus"            # profiles written before poll mode: the bus, as before
    p["body"] = body
    return p


def load_profile() -> dict:
    """The owner's profile; {} if there is none. Lists are always lists, usernames without `@`, target defaults to gate."""
    try:
        with open(profile_path(), encoding="utf-8") as fh:
            return _profile_from_text(fh.read())
    except FileNotFoundError:
        return {}


def _checked(p: dict) -> dict:
    if not p.get("name"):
        return {"ok": False, "error": NOT_CONFIGURED}
    if p["target"] not in TARGETS:
        return {"ok": False, "error": f"profile target must be one of {', '.join(TARGETS)}, got {p['target']}"}
    if p["source"] not in SOURCES:
        return {"ok": False, "error": f"profile source must be one of {', '.join(SOURCES)}, got {p['source']}"}
    bad = [x for x in p["sources"] if x not in POLL_SOURCES]
    if bad:
        return {"ok": False, "error": f"profile sources must be among {', '.join(POLL_SOURCES)}, got {', '.join(bad)}"}
    if p["source"] == "poll" and not p["sources"]:
        return {"ok": False, "error": "profile source: poll needs sources (chats, meetings, mail)"}
    if p["source"] == "poll" and "chats" in p["sources"] and not p["chat_folders"]:
        return {"ok": False, "error": "profile sources has chats: list the chat folders to read in chat_folders"}
    ov = p.get("poll_overlap_hours") or str(OVERLAP_DEFAULT)
    if not re.fullmatch(r"\d{1,3}", ov) or not 1 <= int(ov) <= 720:
        return {"ok": False, "error": f"profile poll_overlap_hours must be whole hours 1..720, got {ov}"}
    return {"ok": True, **{k: p.get(k, "") for k in PROFILE_KEYS}, "poll_overlap_hours": int(ov)}


def cmd_profile() -> dict:
    """For skills (MCP `profile()`): the profile or {ok: false, error} — then the skill stops (intake-onboard)."""
    return _checked(load_profile())


def _changed_keys(old: dict, new: dict) -> list:
    return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))


def save_profile(text) -> dict:
    """intake-onboard writes the profile through this (no file tools needed). Checked first (an invalid text writes
    nothing); over an existing configured profile the identity keys (LOCKED_KEYS) do not change unless env
    INTAKE_PROFILE_WRITABLE=1; the old file is kept as profile.md.bak-<UTC> (last BACKUPS_KEEP). Atomic, 0600.
    -> the profile as profile() will return it + created + changed (keys that differ, `body` included)."""
    if not isinstance(text, str):
        return {"ok": False, "error": "profile text must be a string (frontmatter + body)"}
    new = _profile_from_text(text)
    res = _checked(new)
    if not res["ok"]:
        return res
    os.makedirs(os.path.dirname(profile_path()), exist_ok=True)
    with _profile_locked():
        return _save_profile_locked(text, new, res)


@contextmanager
def _profile_locked():
    with open(profile_path() + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _save_profile_locked(text: str, new: dict, res: dict) -> dict:
    """Under the profile lock: read the current file, refuse identity changes, back it up, write the new one."""
    path = profile_path()
    try:
        with open(path, encoding="utf-8") as fh:
            old_text = fh.read()
    except FileNotFoundError:
        old_text = None
    old = _profile_from_text(old_text) if old_text is not None else {}
    created = not old.get("name")
    changed = _changed_keys(old, new)
    if not created and os.environ.get("INTAKE_PROFILE_WRITABLE") != "1":
        locked_ = [k for k in changed if k in LOCKED_KEYS]
        if locked_:
            return {"ok": False, "error": f"profile keys {', '.join(locked_)} are fixed once set; to change them run "
                                          "intake-onboard with env INTAKE_PROFILE_WRITABLE=1"}
    if old_text is not None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        _atomic_write(f"{path}.bak-{stamp}", old_text)
        baks = sorted(n for n in os.listdir(os.path.dirname(path)) if n.startswith("profile.md.bak-"))
        for n in baks[:-BACKUPS_KEEP]:
            os.unlink(os.path.join(os.path.dirname(path), n))
    _atomic_write(path, text)
    return {**res, "created": created, "changed": changed}


def _owner() -> str:
    """The owner as written in trackers: profile name, else env INTAKE_OWNER; nobody by default."""
    owner = load_profile().get("name") or os.environ.get("INTAKE_OWNER")
    if not owner:
        raise ValueError(NOT_CONFIGURED)
    return owner


# Why an update is worth the owner's attention now: the work itself changed. A question, «what next?», agreeing on a
# call — communication, stays in the journal. `notify` is one of these keys or false.
NOTIFY_WHY = {"blocked": "🚧 встало", "deadline": "⏰ срок", "work": "➕ работа", "decide": "❓ решить"}


def _notify(u: dict) -> bool:
    """An update goes to the thread only with a reason from NOTIFY_WHY — never a bare true, never the owner's own words."""
    why = u.get("notify")
    return isinstance(why, str) and why in NOTIFY_WHY and _norm_quote(u.get("by")) != _norm_quote(_owner())


def _seen_op(op: dict, rows: list, fid: str | None = None, issue=None) -> bool:
    """The same source message(s) already recorded for this matter (`fid`) or this issue (`issue`, work without a
    finding) — a re-run of the same event. A source without `ref` is identified by its label."""
    a = op.get("source") or {}
    ident = lambda s: (s.get("kind"), s.get("ref") or (s.get("label") if issue else None))  # noqa: E731
    for r in rows:
        if fid is not None:
            if r.get("finding") != fid or r.get("event") not in ("updated", "resolved"):
                continue
        elif r.get("event") != "issue_updated" or issue_key(r.get("issue")) != issue:
            continue
        b = r.get("source") or {}
        if not ident(a)[1] or ident(a) != ident(b):
            continue
        la, lb = a.get("lines"), b.get("lines")
        if _lines_ok(la) and _lines_ok(lb) and la[0] <= lb[1] and lb[0] <= la[1]:
            return True
    return False


def render(show: str, batch: int, label: str, items: list, updates=(), resolved=(), auto_lines=None) -> str:
    """Telegram text: header with batch number (survives the 500-char reply quote), then sections —
    new findings (cards), updates of known matters, matters closed in the sources; approvals block."""
    lab = _sanitize(label)
    head = f"📬 Находки {show} №{batch}" + ("" if lab == "?" else f" · {lab}")
    work = [(n, c, m) for n, c, m in items if c.get("kind") != "approval"]
    appr = [(n, c, m) for n, c, m in items if c.get("kind") == "approval"]
    out = [head]
    nos = {finding_id(c): n for n, c, _ in items}
    if work and (updates or resolved):
        out.append("🆕 Новое")
    for n, c, m in work:
        card = _card(c, markdown=True, auto=(auto_lines or {}).get(finding_id(c)))
        card[0] = f"{n}. {card[0]}"
        if m:
            card.append(f"   🔁 похоже на «{_sanitize(m.get('title'))}» ({m.get('task') or m.get('into') or _ref(m, batch, nos)}) — это обновление?")
        out.append("\n".join(card))
    if appr:
        out.append("✅ Одобрено:\n" + "\n".join(f"{n}. {_sanitize(c.get('title'))} — {_who(c)}" for n, c, _ in appr))
    if updates:
        lines = ["🔁 Обновления"]
        for u, m in updates:
            lines.append(f"• {NOTIFY_WHY[u['notify']]} · {_matter_ref(m)} {_sanitize(m.get('title'))} — "
                         f"{_sanitize(u.get('note'))}")
            q = _quote(u)
            if q:
                lines.append("   " + q)
            if u.get("source"):
                lines.append("   📍 " + _where(u, markdown=True))
        out.append("\n".join(lines))
    if resolved:
        lines = ["✅ Закрыто в источниках"]
        for r, m in resolved:
            lines.append(f"• {_matter_ref(m)} {_sanitize(m.get('title'))} — {_sanitize(r.get('reason'))}")
            q = _quote(r)
            if q:
                lines.append("   " + q)
            if r.get("source"):
                lines.append("   📍 " + _where(r, markdown=True))
        out.append("\n".join(lines))
    return "\n\n".join(out)


CHANGES = {"context": "уточнение", "goal": "меняется цель", "cancel": "похоже на отмену", "done_elsewhere": "сделал другой"}


def _matter_ops(inp: dict, known: dict, errors: list) -> tuple:
    """Validate updates / resolved / duplicates against open matters → ([(op, matter)], …)."""
    res = {}
    for key in ("updates", "resolved", "duplicates"):
        ops = inp.get(key) or []
        if not isinstance(ops, list):
            raise ValueError(f"{key} must be a list")
        good = []
        for i, op in enumerate(ops):
            if not isinstance(op, dict) or not op.get("id"):
                errors.append({"section": key, "index": i, "errors": ["need an object with id"]})
                continue
            m = known.get(op["id"])
            if m is None:
                errors.append({"section": key, "index": i, "errors": [f"unknown finding id {op['id']}"]})
                continue
            if m["last"] not in OPEN:
                errors.append({"section": key, "index": i, "errors": [f"finding {op['id']} is {m['last']}, not open"]})
                continue
            need = {"updates": "note", "resolved": "reason"}.get(key)
            if need and not str(op.get(need) or "").strip():
                errors.append({"section": key, "index": i, "errors": [f"missing {need}"]})
                continue
            if key == "updates" and m["last"] == "taken" and op.get("change") not in CHANGES:
                errors.append({"section": key, "index": i,
                               "errors": ["missing change (taken matter: context|goal|cancel|done_elsewhere)"]})
                continue
            if key == "updates" and m["last"] == "taken" and not canon_issue(m.get("task")) and not _memory_task(m):
                errors.append({"section": key, "index": i,
                               "errors": [f"task {m.get('task')} is not a qualified owner/<show>-gate#N issue"]})
                continue
            good.append((op, m))
        res[key] = good
    return res["updates"], res["resolved"], res["duplicates"]


OPEN_UPDATES = 3  # the full history passed Hermes' 50K spill limit; repeats are caught by _seen_op, not by the agent


def _recent(ups: list) -> list:
    """The latest updates only, short — what changed, when, by whom."""
    return [{k: u.get(k) for k in ("at", "note", "by") if u.get(k)} for u in ups[-OPEN_UPDATES:]]


def cmd_open(show: str) -> dict:
    """Live matters of the show — the starting point of every extract run."""
    out = []
    for fid, m in _latest(read_log(show)).items():
        if m["last"] not in OPEN:
            continue
        src = m.get("source") or {}
        out.append({"id": fid, "ref": _matter_ref(m), "state": m["last"], "title": m.get("title"),
                    "entities": m.get("entities") or [], "requested_by": m.get("requested_by"),
                    "quote": (m.get("quote") or "")[:300], "source": {k: src.get(k) for k in ("kind", "ref", "label", "url", "lines")},
                    "at": m.get("at"), "updates": _recent(m.get("updates") or []), "updates_count": len(m.get("updates") or []),
                    "task": m.get("task")})
    out.sort(key=lambda x: x.get("at") or "")
    return {"ok": True, "show": show, "open": out}


def render_open(show: str, items: list) -> str:
    """«Покажи актуальное»: every live matter as the same card the owner saw in «Находки» (who → whom, quote,
    link), plus its latest state from the background updates. items: full matters from _latest (with id)."""
    if not items:
        return f"📋 {show}: открытых дел нет."
    out = [f"📋 Актуальное {show} — {len(items)}"]
    for m in items:
        card = _card(m, markdown=True)
        card[0] = f"{_matter_ref(m)} {card[0]}" + (" · в работе" if m.get("last") == "taken" else "")
        ups = m.get("updates") or []
        if ups:
            last = ups[-1]
            card.append(f"   🔄 сейчас: {_sanitize(last.get('note'))}" + (f" (обновлений: {len(ups)})" if len(ups) > 1 else ""))
            if last.get("source"):
                card.append("   📍 " + _where(last, markdown=True))
        out.append("\n".join(card))
    return "\n\n".join(out)


def open_matters_full(show: str) -> list:
    """Live matters with every recorded field (for render_open), oldest first."""
    items = [{**m, "id": fid} for fid, m in _latest(read_log(show)).items() if m["last"] in OPEN]
    items.sort(key=lambda x: x.get("at") or "")
    return items


CLOSE_RU = {"resolved": "закрыто в источниках", "declined": "снято", "duplicate": "дубль", "done": "сделано",
            "stopped": "остановлено"}
_ISSUE_URL = re.compile(r"^https?://github\.com/[^/\s]+/([^/\s]+)/issues/(\d+)/?$")
_ISSUE_REF = re.compile(r"^(?:(?:[^/\s#]+/)?([^/\s#]+))?#(\d+)$")


def issue_key(s) -> tuple | None:
    """'MAY4VFX/DEMO-gate#41' | 'DEMO-gate#41' | issue URL -> ('demo-gate', 41); '#41' | '41' -> (None, 41); else None."""
    s = str(s or "").strip()
    if s.isdigit():
        return (None, int(s))
    m = _ISSUE_URL.match(s)
    if m:
        return (m.group(1).lower(), int(m.group(2)))
    m = _ISSUE_REF.match(s)
    if m:
        return ((m.group(1) or "").lower() or None, int(m.group(2)))
    return None


def same_issue(a: str, b: str) -> bool:
    ka, kb = issue_key(a), issue_key(b)
    return bool(ka and kb and ka[1] == kb[1] and (ka[0] is None or kb[0] is None or ka[0] == kb[0]))


EVENT_TEXT_MAX = 1000  # reactive/server.py: data.text longer than 1000 chars is rejected


def _clamped(type_: str, data: dict) -> dict:
    if len(data["text"]) > EVENT_TEXT_MAX:  # the router rejects a longer text and drops the whole event
        data["text"] = data["text"][:EVENT_TEXT_MAX - 1] + "…"
    return {"type": type_, "data": data}


def finding_ref(m: dict) -> str:
    return f"№{m.get('batch')}.{m.get('no')}"


def finding_event(type_: str, m: dict, **extra) -> dict:
    """A ready bus event for a journal matter `m` (a shown record: finding, show, batch, no, title, ...)."""
    ref, title = _clean(finding_ref(m)), _clean(m.get("title"))
    data = {"show": m.get("show"), "finding": m.get("finding"), "ref": ref}
    if type_ == "intake.finding.new":
        who = _clean(m.get("requested_by") or m.get("speaker"))
        at = m.get("at") or ""
        src = m.get("source") or {}
        au = m.get("auto") if isinstance(m.get("auto"), dict) and m["auto"].get("would") is not None else None
        data.update(title=title, kind=m.get("kind") or "task", zone=m.get("zone"), requested_by=_clean(m.get("requested_by")) or None,
                    quote=_clean(m.get("quote"), 300),
                    source={"label": src.get("label"), "url": src.get("url")},
                    entities=list(m.get("entities") or []),
                    text=f"📋 {ref} {title} — {who}" + (f" {at[8:10]}.{at[5:7]}" if len(at) >= 10 else ""))
        if au and au["would"]:
            data["auto"] = {"would": au["would"], "needs": list(au.get("needs") or [])}
            if extra.get("auto_line"):
                data["text"] += " · " + extra["auto_line"]
    elif type_ == "intake.finding.closed":
        reason = extra["reason"]
        data.update(reason=reason, title=title, text=f"✔️ {ref} {title} — {CLOSE_RU[reason]}")
    elif type_ == "intake.finding.updated":
        u, issue = extra["u"], extra.get("issue")
        note, by = _clean(u.get("note"), 300), _clean(u.get("by"))
        src = u.get("source") if isinstance(u.get("source"), dict) else {}
        if not m.get("finding"):
            del data["finding"], data["ref"]
        data.update(note=note, by=by or None, source={"label": src.get("label"), "url": _src_url(u) or None})
        if u.get("change") in CHANGES:
            data["change"] = u["change"]
        if issue:
            url = _src_url(u)
            data.update(issue=issue, text=f"📨 по {_short_issue(issue)} новое ({CHANGES[u['change']]}): {note}"
                                          + (f" — {by}" if by else "") + (f"\n{url}" if url else ""))
        else:
            data["text"] = f"🔁 {_clean(_matter_ref(m))} {title} — {note}"
    else:
        raise ValueError(f"unsupported event type: {type_}")
    return _clamped(type_, data)


def _short_issue(s) -> str:
    """'MAY4VFX/DEMO-gate#41' | issue URL -> 'DEMO-gate#41' (keeps the repo's case)."""
    s = _clean(s)
    m = _ISSUE_URL.match(s)
    return f"{m.group(1)}#{m.group(2)}" if m else s.rsplit("/", 1)[-1]


def _src_url(u: dict) -> str:
    src = u.get("source") if isinstance(u.get("source"), dict) else {}
    url = re.sub(r"[\s()\[\]<>]", "", str(src.get("url") or ""))
    return url if url.startswith(("http://", "https://")) and len(url) <= 2000 else ""


def _esc(text: str) -> str:
    """No GitHub pings from chat text: a zero-width space after every bare `@` (idempotent)."""
    return re.sub("@(?!\u200b)", "@\u200b", text)


_GATE_ISSUE = re.compile(r"^(?:https?://github\.com/([^/\s]+)/([^/\s]+)/issues/(\d+)/?|([^/\s#]+)/([^/\s#]+)#(\d+))$")


def canon_issue(s) -> str | None:
    """Any qualified form of a gate issue -> 'owner/repo#N'; None if unqualified or not a *-gate repo."""
    m = _GATE_ISSUE.match(str(s or "").strip())
    if not m:
        return None
    o, r, n = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(4), m.group(5), m.group(6))
    return f"{o}/{r}#{int(n)}" if re.fullmatch(r"[\w.-]+", o) and re.fullmatch(r"[\w.-]+-gate", r) else None


COMMENT_MAX = 4000


def comment_request(issue, body, allowed=None) -> dict:
    """Pure check of a comment before it is posted: -> {ok, repo, number, body} or {ok: False, errors}.
    `allowed` — comma-separated owner/repo list (default: profile gate_repos ∪ env INTAKE_GATE_REPOS);
    empty/unset -> refuse everything. The body is sanitized here too (control chars, length, pings), never trusted as given."""
    if allowed is None:
        allowed = ",".join(load_profile().get("gate_repos") or []) + "," + os.environ.get("INTAKE_GATE_REPOS", "")
    allow = {x.strip().lower() for x in allowed.split(",") if x.strip()}
    c = canon_issue(issue) if isinstance(issue, str) and re.fullmatch(r"[\w.-]+/[\w.-]+-gate#\d+", issue) else None
    if not c:
        return {"ok": False, "errors": ["issue must be owner/<show>-gate#N"]}
    repo, num = c.split("#")
    if repo.lower() not in allow:
        return {"ok": False, "errors": [f"repo {repo} is not allowed (profile gate_repos / INTAKE_GATE_REPOS)"]}
    if not isinstance(body, str):
        return {"ok": False, "errors": ["body must be a string"]}
    text = _esc(re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", body.replace("\t", " "))).strip()[:COMMENT_MAX]
    if not text:
        return {"ok": False, "errors": ["body is empty"]}
    return {"ok": True, "repo": repo, "number": num, "body": text}


def comment_body(u: dict) -> str:
    """Issue comment for an update from the chat; all chat-derived text is sanitized (no control chars, no pings)."""
    src = u.get("source") if isinstance(u.get("source"), dict) else {}
    by, note = _esc(_clean(u.get("by"))), _esc(_clean(u.get("note")))
    head = f"📨 из {'созвона' if src.get('kind') == 'meeting' else 'чата'} ({CHANGES.get(u.get('change'), 'уточнение')}): "
    lines = [head + (f"{by} — " if by else "") + note]
    if _quote(u):
        lines.append("> " + _esc(_quote(u)))
    if src:
        lines.append("📍 " + _where({**u, "source": {**src, "label": _esc(str(src.get("label") or ""))}}, markdown=True))
    return "\n".join(lines)


def _followups(events: list, comments: list = ()) -> dict:
    """Live runs return events/comments under `followups`; a dry-run (--journal) must have no live effects: `dry_followups`."""
    full = {"events": events, "comments": list(comments)}
    if JOURNAL:
        return {"followups": {"events": [], "comments": []}, "dry_followups": full}
    return {"followups": full}


def cmd_show(inp: dict) -> dict:
    if not isinstance(inp, dict):
        raise ValueError("input must be a JSON object")
    show = inp["show"]
    now = datetime.now(timezone.utc)
    errors, fresh = [], []
    findings = inp.get("findings") or []
    if not isinstance(findings, list):
        raise ValueError("findings must be a list")
    zones = set(inp.get("zones") or [])
    am = inp.get("automation") if isinstance(inp.get("automation"), dict) else {}
    # TODO(MAY4VFX/bus_mcp#21): `on` is treated as observe until stage 4 — nothing executes
    observe = am.get("mode") in ("observe", "on")  # observe only: mark and display, nothing executes
    execs = [e for e in am.get("executors") or [] if isinstance(e, dict)]
    for i, c in enumerate(findings):
        if not isinstance(c, dict):
            errors.append({"index": i, "errors": ["finding must be an object"]})
            continue
        try:
            errs = validate(c, zones)
        except (TypeError, AttributeError, KeyError) as e:
            errs = [f"malformed finding: {e}"]
        if errs:
            errors.append({"index": i, "errors": errs})
        elif not observe:
            fresh.append({k: v for k, v in c.items() if k != "auto"})
        else:
            fresh.append(c)
    auto_lines = {}
    for c in fresh:
        if isinstance(c.get("auto"), dict):
            au = c["auto"]
            c["auto"] = {"would": au["would"], "needs": list(au.get("needs") or []),
                         "executors": [e.get("id") for e in auto_executors(au, execs, show)]}
            auto_lines[finding_id(c)] = auto_line(au, execs, show)
    with locked(show):
        rows = read_log(show)
        known = _latest(rows)
        updates, resolved, dups = _matter_ops(inp, known, errors)
        skipped, seen = [], list(rows)
        kept = []
        for u, m in updates:
            if u.get("notify") and not (isinstance(u["notify"], str) and u["notify"] in NOTIFY_WHY):
                skipped.append({"id": m["finding"], "title": m.get("title"), "reason": "notify_without_why"})
            if _seen_op(u, seen, m["finding"]):
                skipped.append({"id": m["finding"], "title": m.get("title"), "reason": "repeat_update"})
                continue
            kept.append((u, m))
            seen.append({"finding": m["finding"], "event": "updated", "source": u.get("source")})
        updates = kept
        loud = [(u, m) for u, m in updates if _notify(u)]
        issue_ups = []
        for i, u in enumerate(inp.get("issue_updates") or []):
            canon = canon_issue(u.get("issue")) if isinstance(u, dict) else None
            key = issue_key(canon)
            if not canon:
                errors.append({"section": "issue_updates", "index": i,
                               "errors": ["issue must be a qualified owner/<show>-gate#N (or its URL)"]})
            elif not str(u.get("note") or "").strip():
                errors.append({"section": "issue_updates", "index": i, "errors": ["missing note"]})
            elif u.get("change") not in CHANGES:
                errors.append({"section": "issue_updates", "index": i,
                               "errors": ["missing change (context|goal|cancel|done_elsewhere)"]})
            elif _seen_op(u, seen, issue=key):
                skipped.append({"issue": canon, "reason": "repeat_update"})
            else:
                u = {**u, "issue": canon}
                issue_ups.append(u)
                seen.append({"event": "issue_updated", "issue": canon, "source": u.get("source")})
        items = []
        for c in fresh:
            status, m = check(c, known, now)
            if status in ("repeat", "lines_taken"):
                skipped.append({"id": finding_id(c), "title": c["title"], "reason": status,
                                "match": m and {"id": m["finding"], "title": m.get("title")}})
                continue
            items.append((c, m))
            known[finding_id(c)] = {**c, "finding": finding_id(c), "at": _now(), "last": "shown"}
        now_s = _now()
        ops_rows = (
            [{"at": now_s, "show": show, "finding": m["finding"], "event": "updated", "rev": inp.get("rev"),
              "notify": _notify(u), **({"why": u["notify"]} if _notify(u) else {}),
              **{k: u.get(k) for k in ("note", "quote", "by", "source") if u.get(k)},
              **({"change": u["change"]} if u.get("change") in CHANGES else {})}
             for u, m in updates]
            + [{"at": now_s, "show": show, "event": "issue_updated", "rev": inp.get("rev"), "issue": u["issue"],
                "change": u["change"], **{k: u.get(k) for k in ("note", "quote", "by", "source") if u.get(k)}}
               for u in issue_ups]
            + [{"at": now_s, "show": show, "finding": m["finding"], "event": "resolved", "rev": inp.get("rev"),
                **{k: r.get(k) for k in ("reason", "quote", "by", "source") if r.get(k)}} for r, m in resolved]
            + [{"at": now_s, "show": show, "finding": m["finding"], "event": "duplicate", "rev": inp.get("rev"),
                **{k: d.get(k) for k in ("quote", "source") if d.get(k)}} for d, m in dups])
        # a taken matter's update goes to its gate issue (comment + event); an untaken one only when loud (Decision 2)
        events, comments = [], []
        for u, m in updates:
            if m["last"] == "taken" and canon_issue(m.get("task")):
                task = canon_issue(m["task"])
                comments.append({"issue": task, "body": comment_body(u)})
                events.append(finding_event("intake.finding.updated", {**m, "show": show}, u=u, issue=task))
            elif _notify(u):
                events.append(finding_event("intake.finding.updated", {**m, "show": show}, u=u))
        for u in issue_ups:
            comments.append({"issue": u["issue"], "body": comment_body(u)})
            events.append(finding_event("intake.finding.updated", {"show": show}, u=u, issue=u["issue"]))
        if not items and not loud and not resolved:
            if ops_rows:
                append(show, ops_rows)
            return {"ok": True, "batch": None, "text": "[SILENT]", "items": [], "skipped": skipped, "errors": errors,
                    "updates": len(updates), "resolved": 0, "duplicates": len(dups), "issue_updates": len(issue_ups),
                    **_followups(events, comments)}
        batch = max([r.get("batch") or 0 for r in rows] + [0]) + 1
        items.sort(key=lambda cm: _order(cm[0]))
        numbered = [(n, c, m) for n, (c, m) in enumerate(items, 1)]
        append(show, [{**c, "at": now_s, "show": show, "finding": finding_id(c), "rev": inp.get("rev"),
                       "event": "shown", "batch": batch, "no": n,
                       "similar_to": m and m["finding"]} for n, c, m in numbered] + ops_rows)
    events = [finding_event("intake.finding.new", {**c, "show": show, "finding": finding_id(c), "at": now_s,
                                                   "batch": batch, "no": n}, auto_line=auto_lines.get(finding_id(c)))
              for n, c, m in numbered] + events
    events += [finding_event("intake.finding.closed", {**m, "show": show}, reason="resolved") for r, m in resolved]
    return {"ok": True, "batch": batch,
            "text": render(show, batch, inp.get("source_label") or "", numbered, loud, resolved, auto_lines),
            "items": [{"no": n, "id": finding_id(c), "title": c["title"], "similar_to": m and m["finding"]}
                      for n, c, m in numbered],
            "skipped": skipped, "errors": errors, "updates": len(updates), "resolved": len(resolved),
            "duplicates": len(dups), "issue_updates": len(issue_ups), **_followups(events, comments)}


def cmd_get(show: str, batch: str, no: int) -> dict:
    shown = [r for r in read_log(show) if r.get("event") == "shown"]
    if not shown:
        return {"ok": False, "error": "journal empty"}
    b = max(r.get("batch") or 0 for r in shown) if batch == "last" else int(batch)
    for r in shown:
        if r.get("batch") == b and r.get("no") == no:
            m = _latest(read_log(show)).get(r.get("finding")) or {}
            return {"ok": True, **r, "id": r.get("finding"), "state": m.get("last", "shown"),
                    "updates": m.get("updates") or [], **{k: m[k] for k in ("task", "into") if m.get(k)}}
    return {"ok": False, "error": f"no finding {b}.{no}"}


MEMORY_PREFIX = "memory:"  # target=memory: «берём» keeps the matter in the agent's memory, no gate issue


def _memory_task(m: dict) -> bool:
    return str(m.get("task") or "").startswith(MEMORY_PREFIX)


def cmd_decide(a) -> dict:
    if a.event == "taken" and (a.task or "").startswith(MEMORY_PREFIX) and a.task != MEMORY_PREFIX + a.id:
        raise ValueError(f"taken into memory: --task must be {MEMORY_PREFIX}{a.id}")
    if a.event == "snoozed":
        try:
            datetime.strptime(a.until or "", "%Y-%m-%d")
        except ValueError:
            raise ValueError("snoozed requires --until YYYY-MM-DD")
    row = {"at": _now(), "show": a.show, "finding": a.id, "event": a.event}
    for k in ("task", "into", "reason", "comment", "until"):
        if getattr(a, k):
            row[k] = getattr(a, k)
    with locked(a.show):
        m = _latest(read_log(a.show)).get(a.id) or {"finding": a.id}
        append(a.show, [row])
    reason = {"declined": "declined", "merged": "duplicate"}.get(a.event)
    ev = finding_event("intake.finding.closed", {**m, "show": a.show}, reason=reason) if reason else None
    if JOURNAL:
        return {"ok": True, "event": None, "dry_event": ev}
    return {"ok": True, "event": ev}


_GATE_CLOSE = {"gate.task.review": "done", "gate.task.closed": "done", "gate.task.stopped": "stopped"}


def cmd_gate_sync(show: str, events: list) -> dict:
    """Bus events gate.task.* / intake.finding.closed(declined) -> journal rows; returns closed events for the bus."""
    if not isinstance(events, list):
        raise ValueError("events must be a list")
    applied, skipped, out = [], [], []
    with locked(show):
        known = _latest(read_log(show))  # read once; updated in place so later events see earlier ones
        rows = []
        for ev in events:
            ev = ev if isinstance(ev, dict) else {}
            t, d = ev.get("type"), ev.get("data")
            d = d if isinstance(d, dict) else {}
            issue, fid = d.get("issue"), d.get("finding")

            def skip(reason, fid=fid):
                skipped.append({"type": t, "issue": issue, "finding": fid, "reason": reason})

            def apply(fid, event, **row):
                rows.append({"at": _now(), "show": show, "finding": fid, "event": event, **row})
                known[fid] = {**known[fid], "last": event, **({"task": row["task"]} if event == "taken" else {})}
                applied.append({"finding": fid, "event": event, "issue": issue})

            if d.get("show") != show:
                skip("other_show")
            elif t in _GATE_CLOSE or t == "gate.task.taken":
                key = issue_key(issue)
                if not key or key[0] is None:  # a bare #N would match another repo's issue with the same number
                    skip("issue_without_repo")
                elif t == "gate.task.taken":
                    m = known.get(fid)
                    if not m:
                        skip("no_finding")
                    elif m["last"] == "taken":
                        skip("already" if issue_key(m.get("task")) == key else "taken_as_other")
                    elif m["last"] not in OPEN:
                        skip("closed")
                    else:
                        task = canon_issue(issue) or canon_issue(d.get("url"))
                        if task:
                            apply(fid, "taken", task=task, by=t)
                        else:  # later updates need owner/<show>-gate#N; an unqualified ref would reject them all
                            skip("issue_not_canonical")
                else:
                    event = _GATE_CLOSE[t]
                    hit = [k for k, m in known.items() if m["last"] == "taken" and issue_key(m.get("task")) == key]
                    if hit:
                        for k in hit:
                            apply(k, event, task=known[k].get("task"), by=t)
                            out.append(finding_event("intake.finding.closed", {**known[k], "show": show}, reason=event))
                    elif any(m["last"] == event and issue_key(m.get("task")) == key for m in known.values()):
                        skip("already")
                    else:
                        skip("no_finding")
            elif t == "intake.finding.closed" and d.get("reason") == "declined":
                m = known.get(fid)
                if not m:
                    skip("no_finding")
                elif m["last"] not in OPEN:
                    skip("already")
                else:
                    apply(fid, "declined", reason="снято в сессии", by=t)
            elif t == "intake.finding.closed":
                skip("own_event")
            else:
                skip("unsupported")
        if rows:
            append(show, rows)
    return {"ok": True, "applied": applied, "skipped": skipped, **_followups(out)}


CLOSED = {"resolved", "declined", "merged", "done", "stopped"}


def _last_activity(rows: list) -> dict:
    """finding id -> latest `at` of any of its rows (an update, a «kept», a decision)."""
    last = {}
    for r in rows:
        if r.get("finding") and r.get("at", "") > last.get(r["finding"], ""):
            last[r["finding"]] = r["at"]
    return last


def _days_since(at: str, now: datetime) -> int:
    return (now - datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).days


def cmd_stale(show: str, days: int) -> dict:
    """Open matters nobody touched for `days`: the owner decides «закрой» / «оставь» (never closed silently).
    Taken matters live in gate, snoozed ones have their own reminder — both skipped."""
    rows, now = read_log(show), datetime.now(timezone.utc)
    last = _last_activity(rows)
    items = []
    for fid, m in _latest(rows).items():
        if m["last"] in ("shown", "updated") and last.get(fid) and _days_since(last[fid], now) >= days:
            items.append({**m, "id": fid, "ref": _matter_ref(m), "silent_days": _days_since(last[fid], now)})
    items.sort(key=lambda x: -x["silent_days"])
    return {"ok": True, "show": show, "items": items}


def render_stale(show: str, items: list) -> str:
    if not items:
        return "[SILENT]"
    out = [f"🕸 Тишина по делам {show}: закрыть или оставить?"]
    for m in items:
        out.append(f"• {m['ref']} {_sanitize(m.get('title'))} — тишина {m['silent_days']} дн")
    out.append("Ответь «закрой №N.K» или «оставь №N.K»; без ответа спрошу через неделю.")
    return "\n".join(out)


def cmd_archive(show: str, days: int) -> dict:
    """Move matters closed more than `days` ago to <SHOW>.archive-<YYYY-MM>.jsonl (month of their last activity).
    Open, taken and snoozed matters always stay. Keeps the live journal — read by every run — small."""
    now = datetime.now(timezone.utc)
    with locked(show):
        rows = read_log(show)
        last = _last_activity(rows)
        gone = {fid for fid, m in _latest(rows).items()
                if m["last"] in CLOSED and _days_since(last[fid], now) >= days}
        if not gone:
            return {"ok": True, "moved_matters": 0, "moved_rows": 0}
        by_month = {}
        for r in rows:
            if r.get("finding") in gone:
                by_month.setdefault(last[r["finding"]][:7], []).append(r)
        base = log_path(show)[:-len(".jsonl")]
        for month, part in by_month.items():
            with open(f"{base}.archive-{month}.jsonl", "a", encoding="utf-8") as fh:
                fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in part)
                fh.flush()
                os.fsync(fh.fileno())
        keep = [r for r in rows if r.get("finding") not in gone]
        tmp = log_path(show) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in keep)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, log_path(show))
    return {"ok": True, "moved_matters": len(gone), "moved_rows": len(rows) - len(keep),
            "archives": sorted(f"{os.path.basename(base)}.archive-{m}.jsonl" for m in by_month)}


def today() -> str:
    """Today's date (YYYY-MM-DD) in INTAKE_TZ (default UTC) — not the machine's local date."""
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(os.environ.get("INTAKE_TZ") or "UTC")).date().isoformat()


def cmd_due(show: str, day: str) -> dict:
    rows = read_log(show)
    known = _latest(rows)
    until = {}
    for r in rows:
        if r.get("event") == "snoozed":
            until[r["finding"]] = r.get("until")
    return {"items": [{**v, "id": k, "until": until[k]} for k, v in known.items()
                      if v["last"] == "snoozed" and until.get(k) and until[k] <= day]}


def render_due(show: str, items: list) -> str:
    """Reminder text: each finding is addressed as №<batch>.<no> so the owner can reply 'берём 17.3'."""
    if not items:
        return "[SILENT]"
    out = [f"⏰ Отложенные находки {show}: пора решить"]
    for m in items:
        card = _card(m, markdown=True)
        card[0] = f"№{m.get('batch')}.{m.get('no')} {card[0]}"
        out.append("\n".join(card))
    return "\n\n".join(out)


def gate_event(type_: str, *, show: str, issue: str, url: str, title: str, entities=(), zone=None,
               auto=False, requested_by=None, note=None, finding=None, ref=None) -> dict:
    if type_ == "gate.task.taken" and not (finding and ref):
        raise ValueError("gate.task.taken requires --finding and --ref")
    title, note, ref, zone = _clean(title), _clean(note), _clean(ref), _clean(zone) or None
    entities, requested_by = [_clean(x) for x in list(entities)[:20]], _clean(requested_by) or None
    show, issue, url = _clean(show, 200), _clean(issue, 200), _clean(url, 500)
    icon = {"gate.task.created": "🆕", "gate.task.review": "👀", "gate.task.stopped": "⏸",
            "gate.task.closed": "✔️", "gate.task.taken": "🙋"}[type_]
    short = issue.split("/")[-1]
    if type_ == "gate.task.taken":
        text = f"{icon} {short} взята — {ref} {title}\n{url}"
        return _clamped(type_, {"show": show, "issue": issue, "url": url, "title": title,
                                "entities": entities, "zone": zone, "auto": bool(auto),
                                "requested_by": requested_by, "finding": finding, "ref": ref, "text": text})
    parts = [f"{icon} {short}"] + [x for x in (", ".join(entities) if entities else None, zone) if x]
    text = " · ".join(parts) + f" — {title}" + (" · 🤖 авто" if auto else "")
    if note:
        text += f"\n{note}"
    text += f"\n{url}"
    return _clamped(type_, {"show": show, "issue": issue, "url": url, "title": title,
                            "entities": entities, "zone": zone, "auto": bool(auto),
                            "requested_by": requested_by, "text": text})


def cmd_stats(show: str, since) -> dict:
    rows = [r for r in read_log(show) if not since or r.get("at", "") >= since]
    rev_of = {r["finding"]: r.get("rev") for r in rows if r.get("event") == "shown"}
    by_event, reasons, by_rev = {}, {}, {}
    decided = set()
    for r in rows:
        ev = r.get("event")
        by_event[ev] = by_event.get(ev, 0) + 1
        rv = by_rev.setdefault(rev_of.get(r.get("finding")) or "?",
                               {"shown": 0, "taken": 0, "declined": 0, "merged": 0, "snoozed": 0, "done": 0, "stopped": 0, "silent": 0})
        if ev in rv:
            rv[ev] += 1
        if ev == "declined":
            reasons[r.get("reason") or "?"] = reasons.get(r.get("reason") or "?", 0) + 1
        if ev != "shown":
            decided.add(r.get("finding"))
    old = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for r in rows:
        if r.get("event") == "shown" and r["finding"] not in decided and r.get("at", "") < old:
            by_rev[r.get("rev") or "?"]["silent"] += 1
    auto = {"would": 0, "taken": 0, "done": 0, "declined": 0}
    for m in _latest(rows).values():
        if (m.get("auto") or {}).get("would"):
            auto["would"] += 1
            if m["last"] in auto:
                auto[m["last"]] += 1
    return {"by_event": by_event, "declined_reasons": reasons, "by_rev": by_rev, "auto": auto}


SPILL_KEEP = ("telegram_msg_id", "date", "sender", "sender_username", "content", "reply_to_msg_id", "topic_id",
              "topic_name", "url", "id")


def spill(path: str, first: int | None = None, last: int | None = None) -> dict:
    """A tool result Hermes saved to a file (>50k chars) → compact JSON, so the agent never improvises
    python -c (the command scanner escalates it, and nobody answers /approve in a webhook session)."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict) and isinstance(data.get("result"), str):
        try:
            data = json.loads(data["result"])
        except ValueError:
            return {"text": data["result"]}
    if not (isinstance(data, dict) and isinstance(data.get("messages"), list)):
        return data if isinstance(data, dict) else {"result": data}
    msgs = data["messages"]
    total = len(msgs)
    if first:
        msgs = msgs[:first]
    if last:
        msgs = msgs[-last:]
    return {"count": total, "shown": len(msgs), "next_cursor": data.get("next_cursor"),
            "messages": [{k: m.get(k) for k in SPILL_KEEP if m.get(k) is not None} for m in msgs]}


def when(iso: str) -> str:
    """Owner-local 'ДД.ММ ЧЧ:ММ' for labels — so the agent never improvises python -c for time."""
    from zoneinfo import ZoneInfo
    dt = datetime.fromisoformat(iso.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo(os.environ.get("INTAKE_TZ") or "UTC")).strftime("%d.%m %H:%M")


# ---- cursors: where poll mode stopped reading each source ----------------------------------------------------------
# $INTAKE_LOG_DIR/cursors.json = {source: {value, at, seen: [ids]}}. The value is opaque to intake (a message id, a timestamp, a
# transcript id — whatever the agent's reader understands). Written under flock, atomically (temp file + rename, 0600):
# a torn cursor would re-read or skip a whole source. A corrupt file is an error, never a silent reset.

CURSOR_NAME_MAX = 128
CURSOR_VALUE_MAX = 1000


def cursors_path() -> str:
    d = log_dir()
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "cursors.json")


def _cursor_name(source) -> str:
    if not isinstance(source, str) or not source.strip() or len(source) > CURSOR_NAME_MAX \
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in source):
        raise ValueError(f"cursor source must be a non-empty string up to {CURSOR_NAME_MAX} chars without control chars")
    return source


@contextmanager
def _cursors_locked():
    with open(cursors_path() + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _read_cursors() -> dict:
    try:
        with open(cursors_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except ValueError as e:
        raise ValueError(f"cursors.json is corrupt ({e}); fix or remove it by hand — not resetting") from None
    if not isinstance(data, dict):
        raise ValueError("cursors.json is corrupt (not an object); fix or remove it by hand — not resetting")
    return data


def _atomic_write(path: str, text: str) -> None:
    """Temp file in the same dir + fsync + rename, mode 0600: readers see the old file or the new one, never half."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=f".{os.path.basename(path)}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _write_cursors(data: dict) -> None:
    _atomic_write(cursors_path(), json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True))


def cursor_get(source: str) -> dict:
    """Lower bound of the next poll of `source`: {ok, source, value (null = never read), at}."""
    name = _cursor_name(source)
    with _cursors_locked():
        cur = _read_cursors().get(name) or {}
    return {"ok": True, "source": name, "value": cur.get("value"), "at": cur.get("at")}


def cursor_set(source: str, value: str, expect=None) -> dict:
    """Move the cursor of `source` (only after the batch was shown). expect — compare-and-set: the current value must
    equal it ("" = never set), else an error and nothing changes. -> {ok, source, value, previous}."""
    name = _cursor_name(source)
    if not isinstance(value, str) or not value or len(value) > CURSOR_VALUE_MAX:
        raise ValueError(f"cursor value must be a non-empty string up to {CURSOR_VALUE_MAX} chars (cursor_reset to clear)")
    with _cursors_locked():
        data = _read_cursors()
        entry = dict(data.get(name) or {})
        prev = entry.get("value")
        if expect is not None and (prev or "") != expect:
            raise ValueError(f"cursor {name}: expect {expect!r} but it is {prev!r} — another run moved it; re-read")
        entry.update(value=value, at=_now())
        data[name] = entry
        _write_cursors(data)
    return {"ok": True, "source": name, "value": value, "previous": prev}


def cursor_reset(source: str) -> dict:
    """Forget where `source` stopped (the next poll starts from its first-run window); the seen-set stays."""
    name = _cursor_name(source)
    with _cursors_locked():
        data = _read_cursors()
        entry = dict(data.get(name) or {})
        prev = entry.pop("value", None)
        entry.pop("at", None)
        if entry:
            data[name] = entry
        else:
            data.pop(name, None)
        _write_cursors(data)
    return {"ok": True, "source": name, "value": None, "previous": prev}


SEEN_CAP = 5000          # newest ids kept per source: far more than one overlap window ever holds
SEEN_ID_MAX = 256


def _seen_ids(ids) -> list:
    if not isinstance(ids, list):
        raise ValueError("ids must be a list of strings (or ints)")
    out = []
    for i in ids:
        if isinstance(i, bool) or not isinstance(i, (str, int)):
            raise ValueError("ids must be strings or ints")
        v = str(i)
        if not v or len(v) > SEEN_ID_MAX or any(ord(ch) < 32 for ch in v):
            raise ValueError(f"id must be 1..{SEEN_ID_MAX} chars without control chars")
        out.append(v)
    return out


def seen_filter(source: str, ids) -> dict:
    """Poll reads with an overlap: of the ids read, the ones not processed yet (order kept, duplicates dropped)."""
    name = _cursor_name(source)
    want = _seen_ids(ids)
    with _cursors_locked():
        seen = set((_read_cursors().get(name) or {}).get("seen") or [])
    out, dup = [], set()
    for v in want:
        if v not in seen and v not in dup:
            out.append(v)
            dup.add(v)
    return {"ok": True, "source": name, "ids": out}


def seen_add(source: str, ids) -> dict:
    """Mark ids of `source` processed (after show_findings ok). Keeps the newest SEEN_CAP. -> {ok, source, added}."""
    name = _cursor_name(source)
    new = _seen_ids(ids)
    with _cursors_locked():
        data = _read_cursors()
        entry = dict(data.get(name) or {})
        seen = list(entry.get("seen") or [])
        have = set(seen)
        added = 0
        for v in new:
            if v not in have:
                seen.append(v)
                have.add(v)
                added += 1
        entry["seen"] = seen[-SEEN_CAP:]
        data[name] = entry
        _write_cursors(data)
    return {"ok": True, "source": name, "added": added}


def _journal_name(v: str) -> str:
    if not re.fullmatch(r"[a-z0-9_-]{1,32}", v):
        raise argparse.ArgumentTypeError("journal: [a-z0-9_-]{1,32}")
    return v


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="intake")
    sub = p.add_subparsers(dest="cmd", required=True)
    sh = sub.add_parser("show")
    sh.add_argument("--file", help="JSON from a file instead of stdin (no echo | python3 pipe, no text in argv)")
    sp = sub.add_parser("spill", help="read a Hermes spillover file of a big tool result (fetch_messages etc.)")
    sp.add_argument("path")
    sp.add_argument("--first", type=int)
    sp.add_argument("--last", type=int)
    wh = sub.add_parser("when", help="ISO time → 'ДД.ММ ЧЧ:ММ' in INTAKE_TZ (default UTC)")
    wh.add_argument("iso")
    op = sub.add_parser("open"); op.add_argument("--show", required=True)
    op.add_argument("--render", action="store_true", help="add text: live matters with their latest state")
    g = sub.add_parser("get")
    g.add_argument("--show", required=True)
    g.add_argument("--batch", default="last")
    g.add_argument("--no", type=int, required=True)
    d = sub.add_parser("decide")
    d.add_argument("--show", required=True)
    d.add_argument("--id", required=True)
    d.add_argument("--event", required=True, choices=["taken", "merged", "declined", "snoozed", "kept", "done", "stopped"])
    for k in ("task", "into", "reason", "comment", "until"):
        d.add_argument(f"--{k}")
    du = sub.add_parser("due")
    du.add_argument("--show", required=True)
    du.add_argument("--date", help="YYYY-MM-DD; default today in INTAKE_TZ")
    du.add_argument("--render", action="store_true", help="add ready reminder text with №batch.no")
    ge = sub.add_parser("gate-event")
    ge.add_argument("--type", required=True,
                    choices=["gate.task.created", "gate.task.review", "gate.task.stopped", "gate.task.closed",
                             "gate.task.taken"])
    ge.add_argument("--finding")
    ge.add_argument("--ref")
    for k in ("show", "issue", "url", "title"):
        ge.add_argument(f"--{k}", required=True)
    ge.add_argument("--entities", default="")
    ge.add_argument("--zone")
    ge.add_argument("--auto", action="store_true")
    ge.add_argument("--requested-by")
    ge.add_argument("--note")
    gs = sub.add_parser("gate-sync", help="gate.task.* / «сними» events (JSON list from a file) -> findings journal")
    gs.add_argument("--show", required=True)
    gs.add_argument("--file", required=True)
    sl = sub.add_parser("stale", help="open matters silent for N days (weekly «закрой/оставь»)")
    sl.add_argument("--show", required=True)
    sl.add_argument("--days", type=int, default=14)
    sl.add_argument("--render", action="store_true")
    ar = sub.add_parser("archive", help="move matters closed N+ days ago to <SHOW>.archive-<YYYY-MM>.jsonl")
    ar.add_argument("--show", required=True)
    ar.add_argument("--days", type=int, default=30)
    sub.add_parser("profile", help="owner profile from $INTAKE_HOME/profile.md (or ok:false — not configured)")
    cu = sub.add_parser("cursor", help="poll mode: where reading of a source stopped ($INTAKE_LOG_DIR/cursors.json)")
    cu.add_argument("op", choices=["get", "set", "reset"])
    cu.add_argument("--source", required=True, help="chats:<folder> | meetings | mail | any name the skill uses")
    cu.add_argument("--value", help="set: the new cursor (required)")
    cu.add_argument("--expect", help="set: compare-and-set — the current value ('' = never set)")
    se = sub.add_parser("seen", help="poll mode: ids of a source already processed (overlap re-reads)")
    se.add_argument("op", choices=["filter", "add"])
    se.add_argument("--source", required=True)
    se.add_argument("--ids", nargs="+", required=True)
    st = sub.add_parser("stats")
    st.add_argument("--show", required=True)
    st.add_argument("--since")
    for sp_ in (sh, op, g, d, gs):
        sp_.add_argument("--journal", type=_journal_name, help="separate dry-run journal <SHOW>.<NAME>.jsonl")
    a = p.parse_args(argv)
    global JOURNAL
    JOURNAL = getattr(a, "journal", None)
    try:
        if a.cmd == "open":
            res = cmd_open(a.show)
            if a.render:
                res = {**res, "text": render_open(a.show, open_matters_full(a.show))}
        elif a.cmd == "show":
            if a.file:
                with open(a.file, encoding="utf-8") as fh:
                    res = cmd_show(json.load(fh))
            else:
                res = cmd_show(json.load(sys.stdin))
        elif a.cmd == "spill":
            res = spill(a.path, a.first, a.last)
        elif a.cmd == "when":
            res = {"when": when(a.iso)}
        elif a.cmd == "get":
            res = cmd_get(a.show, a.batch, a.no)
        elif a.cmd == "decide":
            res = cmd_decide(a)
        elif a.cmd == "due":
            res = cmd_due(a.show, a.date or today())
            if a.render:
                res = {**res, "count": len(res["items"]), "text": render_due(a.show, res["items"])}
        elif a.cmd == "stale":
            res = cmd_stale(a.show, a.days)
            if a.render:
                res = {**res, "text": render_stale(a.show, res["items"])}
        elif a.cmd == "archive":
            res = cmd_archive(a.show, a.days)
        elif a.cmd == "gate-sync":
            with open(a.file, encoding="utf-8") as fh:
                res = cmd_gate_sync(a.show, json.load(fh))
        elif a.cmd == "profile":
            res = cmd_profile()
        elif a.cmd == "cursor":
            if a.op == "set" and a.value is None:
                p.error("cursor set needs --value (cursor reset clears it)")
            res = (cursor_get(a.source) if a.op == "get" else cursor_reset(a.source) if a.op == "reset"
                   else cursor_set(a.source, a.value, a.expect))
        elif a.cmd == "seen":
            res = seen_filter(a.source, a.ids) if a.op == "filter" else seen_add(a.source, a.ids)
        elif a.cmd == "gate-event":
            res = gate_event(a.type, show=a.show, issue=a.issue, url=a.url, title=a.title,
                             entities=[x.strip() for x in a.entities.split(",") if x.strip()], zone=a.zone, auto=a.auto,
                             requested_by=a.requested_by, note=a.note, finding=a.finding, ref=a.ref)
        else:
            res = cmd_stats(a.show, a.since)
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
        print(json.dumps({"ok": False, "errors": [str(e)]}, ensure_ascii=False))
        return 2
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
