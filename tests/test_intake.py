import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parents[1] / "bin" / "intake.py"
sys.path.insert(0, str(BIN.parent))
import intake  # noqa: E402


@pytest.fixture(autouse=True)
def _intake_env(monkeypatch, tmp_path_factory):
    """Hermetic profile: an empty INTAKE_HOME, owner from the env fallback (old tests speak of Пётр)."""
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path_factory.mktemp("home")))
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path_factory.mktemp("log")))   # never the real ~/.vfx-intake
    monkeypatch.setenv("INTAKE_OWNER", "Петров Пётр")
    monkeypatch.delenv("INTAKE_GATE_REPOS", raising=False)


def run(args, stdin=None, log_dir=None):
    env = {**os.environ, "INTAKE_LOG_DIR": str(log_dir)}
    p = subprocess.run([sys.executable, str(BIN), *args], input=json.dumps(stdin) if stdin is not None else None,
                       capture_output=True, text=True, env=env)
    return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else None)


def f(title="Перерендерить дым в sh_1040", lines=(10, 12), ref="ot-1", kind="meeting", part=None, **kw):
    src = {"kind": kind, "ref": ref, "at": 600, "url": "https://ot/t/1?t=600", "label": "созвон 08.10",
           "lines": list(lines)}
    if part:
        src["part"] = part
    return {"show": "DEMO", "kind": "task", "nature": "work", "title": title, "description": "по нотам",
            "zone": "CG", "confidence": "high", "quote": "дым в сороковом", "speaker": "Орлов Сергей",
            "requested_by": "Орлов Сергей", "assignee": "Петров Пётр", "entities": ["sh_1040"],
            "source": src, "extractor": {"skill": "extract", "rev": "abc123"}, **kw}


def show(log_dir, findings, label="созвон 08.10"):
    return run(["show"], {"show": "DEMO", "rev": "abc123", "source_label": label, "findings": findings}, log_dir)


def test_id_from_lines_and_part():
    a = intake.finding_id(f())
    assert a == intake.finding_id(f(title="другое"))           # id — от источника и строк
    assert a != intake.finding_id(f(part=2))
    assert a != intake.finding_id(f(lines=(10, 13)))
    nolines = f()
    del nolines["source"]["lines"]
    assert len(intake.finding_id(nolines)) == 16


def test_show_new_then_repeat_is_silent(tmp_path):
    code, r = show(tmp_path, [f()])
    assert code == 0 and r["batch"] == 1 and r["items"][0]["no"] == 1
    assert "Перерендерить дым в sh_1040" in r["text"] and r["text"].startswith("📬 Находки DEMO №1")
    code, r2 = show(tmp_path, [f()])
    assert r2["batch"] is None and r2["text"] == "[SILENT]" and r2["skipped"][0]["reason"] == "repeat"


def test_similar_other_wording_is_flagged_not_dropped(tmp_path):
    show(tmp_path, [f(title="Подготовить полный ассет корабля в USD для вендоров", lines=(1, 2), entities=[])])
    _, r = show(tmp_path, [f(title="Подготовить полный ассет корабля в USD", lines=(50, 51), ref="ot-2", entities=[])])
    assert r["items"][0]["similar_to"] is not None
    assert "🔁 похоже на" in r["text"]


def test_other_shot_is_new(tmp_path):
    show(tmp_path, [f(title="Перерендерить дым в sh_1040")])
    _, r = show(tmp_path, [f(title="Перерендерить дым в sh_1050", entities=["sh_1050"], lines=(80, 81))])
    assert r["items"][0]["similar_to"] is None


def test_same_lines_different_task_is_lines_taken(tmp_path):
    show(tmp_path, [f(title="Перерендерить дым в sh_1040")])
    _, r = show(tmp_path, [f(title="Поправить камеру в sh_0300", entities=["sh_0300"], quote="и камеру в трёхсотом ниже")])
    assert r["skipped"][0]["reason"] == "lines_taken"
    _, r2 = show(tmp_path, [f(title="Поправить камеру в sh_0300", entities=["sh_0300"], part=2,
                              quote="и камеру в трёхсотом ниже")])
    assert r2["items"]


def test_invalid_finding_reported_not_shown(tmp_path):
    bad = f()
    bad["confidence"] = "very"
    code, r = show(tmp_path, [bad])
    assert code == 0 and r["errors"][0]["index"] == 0 and r["text"] == "[SILENT]"


def test_get_by_batch_and_last(tmp_path):
    show(tmp_path, [f(), f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31))])
    _, g = run(["get", "--show", "DEMO", "--batch", "1", "--no", "2"], log_dir=tmp_path)
    assert g["title"] == "Опустить камеру в sh_0300" and g["batch"] == 1
    _, g2 = run(["get", "--show", "DEMO", "--batch", "last", "--no", "1"], log_dir=tmp_path)
    assert g2["title"] == "Перерендерить дым в sh_1040"


def test_decide_and_declined_can_resurface(tmp_path):
    _, r = show(tmp_path, [f()])
    fid = r["items"][0]["id"]
    run(["decide", "--show", "DEMO", "--id", fid, "--event", "declined", "--reason", "не моё"], log_dir=tmp_path)
    _, r2 = show(tmp_path, [f(title="Перерендерить дым в sh_1040 заново", lines=(90, 91), ref="ot-3")])
    assert r2["items"][0]["similar_to"] is None          # отклонённое не глушит новое упоминание


def test_due_snoozed(tmp_path):
    _, r = show(tmp_path, [f()])
    fid = r["items"][0]["id"]
    run(["decide", "--show", "DEMO", "--id", fid, "--event", "snoozed", "--until", "2026-10-16"], log_dir=tmp_path)
    _, d1 = run(["due", "--show", "DEMO", "--date", "2026-10-15"], log_dir=tmp_path)
    _, d2 = run(["due", "--show", "DEMO", "--date", "2026-10-16"], log_dir=tmp_path)
    assert d1["items"] == [] and d2["items"][0]["id"] == fid


def test_card_format_dna(tmp_path):
    comm = f(title="Спросить вендора про павильон", nature="comm", confidence="low", lines=(5, 5))
    work = f()
    _, r = show(tmp_path, [comm, work])
    text = r["text"]
    assert "Спросить вендора" not in text and "comm is not a finding" in r["errors"][0]["errors"][0]
    assert "🔥 срочно · ✏️ правка · 🛠 работа · CG" in text
    assert "👤 от Орлов Сергей → Петров Пётр" in text
    assert "«дым в сороковом»" in text and "[открыть](https://ot/t/1?t=600)" in text
    assert "Ответь" not in text                                              # без подвала-инструкции


def test_chat_without_url_shows_label(tmp_path):
    c = f(kind="chat", ref="chat-1")
    c["source"]["url"] = None
    c["source"]["label"] = "ЦУП 2, 09.10 12:08"
    _, r = show(tmp_path, [c])
    assert "ЦУП 2, 09.10 12:08 · ссылки нет (обычная группа)" in r["text"]


def test_approval_separate_block(tmp_path):
    a = f(title="Вода в sh_0300 утверждена")
    a["kind"] = "approval"          # f(kind=...) is the SOURCE kind, so set the finding kind explicitly
    _, r = show(tmp_path, [a])
    assert "✅" in r["text"]


def test_parallel_show_no_lost_lines(tmp_path):
    def one(i):
        show(tmp_path, [f(title=f"Задача номер {i} про объект{i}", entities=[f"obj_{i}0"], lines=(i * 10, i * 10 + 1),
                          ref=f"src-{i}")])
    ts = [threading.Thread(target=one, args=(i,)) for i in range(1, 9)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    rows = [json.loads(x) for x in (tmp_path / "DEMO.jsonl").read_text().splitlines()]
    assert len([x for x in rows if x["event"] == "shown"]) == 8
    assert len({x["batch"] for x in rows}) == 8                              # номера пачек не совпали


def test_corrupt_line_skipped(tmp_path):
    show(tmp_path, [f()])
    with open(tmp_path / "DEMO.jsonl", "a") as fh:
        fh.write('{"broken": \n')
    code, r = show(tmp_path, [f(title="Новая задача про sh_2000", entities=["sh_2000"], lines=(200, 201))])
    assert code == 0 and r["batch"] == 2


def test_gate_event_text_and_auto():
    ev = intake.gate_event("gate.task.created", show="DEMO", issue="MAY4VFX/DEMO-gate#41",
                           url="https://github.com/MAY4VFX/DEMO-gate/issues/41", title="sh_0300 — камера ниже",
                           entities=["sh_0300"], zone="CG", auto=True, requested_by="Орлов Сергей")
    assert ev["type"] == "gate.task.created" and ev["data"]["auto"] is True
    assert ev["data"]["text"].startswith("🆕 DEMO-gate#41 · sh_0300 · CG — sh_0300 — камера ниже · 🤖 авто")


def test_stats(tmp_path):
    _, r = show(tmp_path, [f(), f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31))])
    a, b = r["items"][0]["id"], r["items"][1]["id"]
    run(["decide", "--show", "DEMO", "--id", a, "--event", "taken", "--task", "MAY4VFX/DEMO-gate#41"], log_dir=tmp_path)
    run(["decide", "--show", "DEMO", "--id", b, "--event", "declined", "--reason", "не моё"], log_dir=tmp_path)
    _, s = run(["stats", "--show", "DEMO"], log_dir=tmp_path)
    assert s["by_rev"]["abc123"]["taken"] == 1 and s["declined_reasons"] == {"не моё": 1}


def test_similar_within_same_call_has_batch_number(tmp_path):
    a = f(title="Подготовить полный ассет корабля в USD для вендоров", lines=(1, 2), entities=[])
    b = f(title="Подготовить полный ассет корабля в USD", lines=(50, 51), ref="ot-2", entities=[])
    _, r = show(tmp_path, [a, b])
    assert "None" not in r["text"] and "(находка №1.1)" in r["text"]


def test_get_has_id(tmp_path):
    _, r = show(tmp_path, [f()])
    _, g = run(["get", "--show", "DEMO", "--batch", "last", "--no", "1"], log_dir=tmp_path)
    assert g["id"] == r["items"][0]["id"]


def test_malformed_input_exit_2(tmp_path):
    code, r = run(["show"], [1, 2], tmp_path)
    assert code == 2 and r["ok"] is False
    code, r = show(tmp_path, ["строка", f()])
    assert code == 0 and r["errors"] == [{"index": 0, "errors": ["finding must be an object"]}] and r["batch"] == 1
    odd = f()
    odd["nature"] = ["x"]
    odd["confidence"] = {"a": 1}
    code, r = show(tmp_path, [odd])
    assert code == 0 and r["errors"][0]["index"] == 0


def test_similar_to_taken_shows_task(tmp_path):
    _, r = show(tmp_path, [f(title="Подготовить полный ассет корабля в USD для вендоров", lines=(1, 2), entities=[])])
    run(["decide", "--show", "DEMO", "--id", r["items"][0]["id"], "--event", "taken", "--task", "DEMO-gate#41"],
        log_dir=tmp_path)
    _, r2 = show(tmp_path, [f(title="Подготовить полный ассет корабля в USD", lines=(50, 51), ref="ot-2", entities=[])])
    assert "(DEMO-gate#41)" in r2["text"]
    _, r3 = show(tmp_path, [f(title="Подготовить полный ассет корабля в USD вендору", lines=(60, 61), ref="ot-3", entities=[])])
    assert "None" not in r3["text"]


def test_merged_shows_target(tmp_path):
    _, r = show(tmp_path, [f(title="Подготовить полный ассет корабля в USD для вендоров", lines=(1, 2), entities=[])])
    run(["decide", "--show", "DEMO", "--id", r["items"][0]["id"], "--event", "merged", "--into", "DEMO-gate#7"],
        log_dir=tmp_path)
    _, r2 = show(tmp_path, [f(title="Подготовить полный ассет корабля в USD", lines=(50, 51), ref="ot-2", entities=[])])
    assert "(DEMO-gate#7)" in r2["text"]


def test_snooze_requires_valid_until(tmp_path):
    _, r = show(tmp_path, [f()])
    fid = r["items"][0]["id"]
    for extra in ([], ["--until", "завтра"]):
        code, out = run(["decide", "--show", "DEMO", "--id", fid, "--event", "snoozed", *extra], log_dir=tmp_path)
        assert code == 2 and out["ok"] is False


def test_parallel_same_finding_single_row(tmp_path):
    ts = [threading.Thread(target=lambda: show(tmp_path, [f()])) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    rows = [json.loads(x) for x in (tmp_path / "DEMO.jsonl").read_text().splitlines()]
    assert len([x for x in rows if x["event"] == "shown"]) == 1


def test_gate_event_cli_strips_entities(tmp_path):
    rc, out = run(["gate-event", "--type", "gate.task.created", "--show", "DEMO", "--issue", "DEMO-gate#41",
                   "--url", "https://x/41", "--title", "t", "--entities", "a, b ,, "], log_dir=tmp_path)
    assert rc == 0 and out["data"]["entities"] == ["a", "b"]


def test_render_without_source_label_has_no_question_mark():
    text = intake.render("DEMO", 3, "", [(1, f(), None)])
    assert text.splitlines()[0] == "📬 Находки DEMO №3"
    text = intake.render("DEMO", 3, "   ", [(1, f(), None)])
    assert text.splitlines()[0] == "📬 Находки DEMO №3"


def test_due_render_lists_batch_no(tmp_path):
    show(tmp_path, [f()])
    rc, out = run(["get", "--show", "DEMO", "--batch", "1", "--no", "1"], log_dir=tmp_path)
    run(["decide", "--show", "DEMO", "--id", out["id"], "--event", "snoozed", "--until", "2026-10-01"], log_dir=tmp_path)
    rc, out = run(["due", "--show", "DEMO", "--date", "2026-10-09", "--render"], log_dir=tmp_path)
    assert rc == 0 and out["count"] == 1
    assert "№1.1" in out["text"] and "Перерендерить дым" in out["text"]
    rc, out = run(["due", "--show", "DEMO", "--date", "2026-09-01", "--render"], log_dir=tmp_path)
    assert out["count"] == 0 and out["text"] == "[SILENT]"


def test_same_message_renumbered_part_is_repeat(tmp_path):
    a = f(title="Запустить аренду рендер-фермы вместе с Олегом Сидоровым", kind="chat", ref="chat-9",
          lines=(1393, 1393), part=5, quote="@other_nick @owner_nick - нужно объединить усилия и запустить аренду фермы")
    show(tmp_path, [a])
    b = f(title="Запустить аренду рендер-фермы", kind="chat", ref="chat-9", lines=(1393, 1393), part=10,
          quote="4) @other_nick @owner_nick - нужно объединить усилия и запустить аренду фермы")
    _, r = show(tmp_path, [b])
    assert r["text"] == "[SILENT]" and r["skipped"][0]["reason"] == "repeat"


def test_same_message_other_item_is_new(tmp_path):
    show(tmp_path, [f(kind="chat", ref="chat-9", lines=(1393, 1393), part=1, quote="1) Волны для Шторма — отдали ли Жене")])
    _, r = show(tmp_path, [f(title="Согласовать sh_0800", entities=["sh_0800"], kind="chat", ref="chat-9",
                             lines=(1393, 1393), part=2, quote="800 - согласовать с АВ и отдать ИИ")])
    assert r["items"] and r["items"][0]["similar_to"] is None


def _show_full(log_dir, findings=(), updates=(), resolved=(), duplicates=()):
    return run(["show"], {"show": "DEMO", "rev": "r2", "source_label": "чат", "findings": list(findings),
                          "updates": list(updates), "resolved": list(resolved), "duplicates": list(duplicates)}, log_dir)


def test_open_lists_live_matters(tmp_path):
    _, r = show(tmp_path, [f(), f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31))])
    a, b = r["items"][0]["id"], r["items"][1]["id"]
    run(["decide", "--show", "DEMO", "--id", b, "--event", "declined", "--reason", "не моё"], log_dir=tmp_path)
    _, o = run(["open", "--show", "DEMO"], log_dir=tmp_path)
    assert [x["id"] for x in o["open"]] == [a] and o["open"][0]["ref"] == "№1.1"


def test_update_and_resolve_render_sections_and_journal(tmp_path):
    _, r = show(tmp_path, [f(), f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31))])
    a, b = r["items"][0]["id"], r["items"][1]["id"]
    _, r2 = _show_full(tmp_path,
                       updates=[{"id": a, "note": "Ольга снова напоминает", "quote": "ЗАДАЧА ВИСИТ", "notify": "deadline",
                                 "source": {"kind": "chat", "label": "ЦУП 2, 12.10 06:58"}}],
                       resolved=[{"id": b, "reason": "ты ответил в чате", "quote": "сделал",
                                  "source": {"kind": "chat", "label": "Serg M, 12.10"}}])
    assert r2["batch"] == 2 and r2["updates"] == 1 and r2["resolved"] == 1
    t = r2["text"]
    assert "🔁 Обновления" in t and "№1.1" in t and "Ольга снова напоминает" in t
    assert "✅ Закрыто в источниках" in t and "№1.2" in t
    _, o = run(["open", "--show", "DEMO"], log_dir=tmp_path)
    assert [x["id"] for x in o["open"]] == [a] and o["open"][0]["updates"][0]["note"] == "Ольга снова напоминает"


def test_duplicates_only_are_silent_but_journaled(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _, r2 = _show_full(tmp_path, duplicates=[{"id": a, "source": {"kind": "chat", "label": "копия"}}])
    assert r2["text"] == "[SILENT]" and r2["duplicates"] == 1
    rows = [json.loads(x) for x in (tmp_path / "DEMO.jsonl").read_text().splitlines()]
    assert rows[-1]["event"] == "duplicate"
    _, o = run(["open", "--show", "DEMO"], log_dir=tmp_path)
    assert o["open"][0]["state"] == "shown"


def test_ops_on_unknown_or_closed_are_errors(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    run(["decide", "--show", "DEMO", "--id", a, "--event", "declined", "--reason", "x"], log_dir=tmp_path)
    _, r2 = _show_full(tmp_path, updates=[{"id": a, "note": "n"}, {"id": "nope", "note": "n"}],
                       resolved=[{"id": a}])
    assert r2["text"] == "[SILENT]" and len(r2["errors"]) == 3


def test_update_of_taken_matter_keeps_task_ref(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    run(["decide", "--show", "DEMO", "--id", a, "--event", "taken", "--task", "MAY4VFX/DEMO-gate#88"], log_dir=tmp_path)
    _, r2 = _show_full(tmp_path, updates=[{"id": a, "note": "Апаликов: надо ещё simproxy", "notify": "work",
                                                   "change": "context"}])
    assert "MAY4VFX/DEMO-gate#88" in r2["text"]
    _, o = run(["open", "--show", "DEMO"], log_dir=tmp_path)
    assert o["open"][0]["state"] == "taken" and o["open"][0]["task"] == "MAY4VFX/DEMO-gate#88"


def test_copy_of_same_text_in_same_chat_is_repeat(tmp_path):
    q = "собрать крайние версии аниматиков от Апаликова, подставить в монтаж или отдать Паше"
    show(tmp_path, [f(kind="chat", ref="chat-7", lines=(1457, 1457), quote="2) @owner_nick - " + q)])
    _, r = show(tmp_path, [f(title="Собрать аниматики в монтаж", kind="chat", ref="chat-7", lines=(1458, 1458), quote=q)])
    assert r["skipped"][0]["reason"] == "repeat"


def test_short_common_phrase_in_other_message_is_not_merged(tmp_path):
    show(tmp_path, [f(kind="chat", ref="chat-7", lines=(10, 10), quote="ок, сделаю")])
    _, r = show(tmp_path, [f(title="Опустить камеру в sh_0300", entities=["sh_0300"], kind="chat", ref="chat-7",
                             lines=(50, 50), quote="ок, сделаю")])
    assert r["items"]


def test_show_from_file_same_as_stdin(tmp_path):
    payload = {"show": "DEMO", "rev": "abc123", "source_label": "созвон 08.10", "zones": ["CG"], "findings": [f()]}
    src = tmp_path / "in.json"
    src.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    code, out = run(["show", "--file", str(src)], log_dir=tmp_path / "log")
    assert code == 0 and out["batch"] == 1 and "Перерендерить дым" in out["text"]
    code, out = run(["show"], stdin=payload, log_dir=tmp_path / "log")
    assert code == 0 and out["text"] == "[SILENT]"  # same finding again — repeat


def test_when_owner_local(tmp_path, monkeypatch):
    monkeypatch.delenv("INTAKE_TZ", raising=False)
    code, out = run(["when", "2026-10-13T06:43:22+00:00"], log_dir=tmp_path)
    assert code == 0 and out == {"when": "13.10 06:43"}                    # default UTC
    monkeypatch.setenv("INTAKE_TZ", "Europe/Madrid")
    code, out = run(["when", "2026-10-13T06:43:22+00:00"], log_dir=tmp_path)
    assert code == 0 and out == {"when": "13.10 08:43"}


def test_spill_reads_hermes_spillover(tmp_path):
    inner = {"messages": [{"telegram_msg_id": i, "content": f"сообщение {i}", "sender": "Ольга", "raw": "x" * 50}
                          for i in range(10)], "next_cursor": "c1", "count": 10}
    p = tmp_path / "call_x.txt"
    p.write_text(json.dumps({"result": json.dumps(inner, ensure_ascii=False)}), encoding="utf-8")
    code, out = run(["spill", str(p), "--last", "3"], log_dir=tmp_path)
    assert code == 0 and out["count"] == 10 and out["shown"] == 3 and out["next_cursor"] == "c1"
    assert [m["telegram_msg_id"] for m in out["messages"]] == [7, 8, 9] and "raw" not in out["messages"][0]


def _up(a, note="Сидоров зарегистрировался", lines=(500, 500), **kw):
    return {"id": a, "note": note, "quote": "зарегался", "by": "Сидоров Олег",
            "source": {"kind": "chat", "ref": "chat-rv", "lines": list(lines), "label": "R V, 13.10 17:38"}, **kw}


def _rows(tmp_path):
    return [json.loads(x) for x in (tmp_path / "DEMO.jsonl").read_text().splitlines()]


def test_quiet_update_is_journaled_not_shown(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _, r2 = _show_full(tmp_path, updates=[_up(a)])
    assert r2["text"] == "[SILENT]" and r2["updates"] == 1 and r2["batch"] is None
    assert _rows(tmp_path)[-1]["event"] == "updated" and _rows(tmp_path)[-1]["notify"] is False
    _, o = run(["open", "--show", "DEMO"], log_dir=tmp_path)
    assert o["open"][0]["updates"][-1]["note"] == "Сидоров зарегистрировался"


def test_important_update_is_shown(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _, r2 = _show_full(tmp_path, updates=[_up(a, note="Сидоров не может зарегистрироваться", notify="blocked")])
    assert "🔁 Обновления" in r2["text"] and "🚧 встало · №1.1" in r2["text"] and "не может зарегистрироваться" in r2["text"]
    assert _rows(tmp_path)[-1]["why"] == "blocked"


def test_loud_update_needs_a_reason(tmp_path):
    """«Какие действия дальше?» — communication: a bare true or an unknown reason stays quiet."""
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _, r2 = _show_full(tmp_path, updates=[_up(a, note="Сидоров спросил, что дальше", notify=True),
                                          _up(a, note="договорились созвониться", lines=(501, 501), notify="call")])
    assert r2["text"] == "[SILENT]" and r2["updates"] == 2
    assert [x["reason"] for x in r2["skipped"]] == ["notify_without_why"] * 2
    assert all(x["notify"] is False and "why" not in x for x in _rows(tmp_path)[-2:])


def test_owner_own_update_never_shown(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _, r2 = _show_full(tmp_path, updates=[_up(a, note="Пётр спросил статус", by="Петров Пётр", notify="decide")])
    assert r2["text"] == "[SILENT]" and _rows(tmp_path)[-1]["notify"] is False


def test_same_update_twice_is_dropped(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _show_full(tmp_path, updates=[_up(a, notify="work")])
    n = len(_rows(tmp_path))
    _, r2 = _show_full(tmp_path, updates=[_up(a, note="другими словами", notify="work")])
    assert r2["text"] == "[SILENT]" and r2["updates"] == 0 and len(_rows(tmp_path)) == n
    assert r2["skipped"][0]["reason"] == "repeat_update"


def test_get_has_state_and_history(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _show_full(tmp_path, updates=[_up(a)])
    _, g = run(["get", "--show", "DEMO", "--batch", "1", "--no", "1"], log_dir=tmp_path)
    assert g["state"] == "updated" and g["updates"][0]["note"] == "Сидоров зарегистрировался"


def test_open_render_shows_latest_state(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _show_full(tmp_path, updates=[_up(a, note="первое", lines=(1, 1)), _up(a, note="последнее", lines=(2, 2))])
    _, o = run(["open", "--show", "DEMO", "--render"], log_dir=tmp_path)
    t = o["text"]
    assert "№1.1" in t and "Перерендерить дым в sh_1040" in t and "последнее" in t and "первое" not in t
    assert "👤 от Орлов Сергей → Петров Пётр" in t and "[открыть](https://ot/t/1?t=600)" in t
    assert "R V, 13.10 17:38" in t and "обновлений: 2" in t
    _, e = run(["open", "--show", "XX", "--render"], log_dir=tmp_path)
    assert "нет" in e["text"]


def test_dry_journal_is_separate(tmp_path):
    run(["show", "--journal", "dry"], {"show": "DEMO", "rev": "r", "source_label": "x", "findings": [f()]}, tmp_path)
    assert (tmp_path / "DEMO.dry.jsonl").exists() and not (tmp_path / "DEMO.jsonl").exists()
    _, o = run(["open", "--show", "DEMO", "--journal", "dry"], log_dir=tmp_path)
    assert len(o["open"]) == 1
    p = subprocess.run([sys.executable, str(BIN), "open", "--show", "DEMO", "--journal", "../x"], capture_output=True,
                       text=True, env={**os.environ, "INTAKE_LOG_DIR": str(tmp_path)})
    assert p.returncode != 0


def _age(tmp_path, fid, days):
    """Shift every journal row of a finding back by N days."""
    from datetime import datetime, timedelta, timezone
    rows = _rows(tmp_path)
    for r in rows:
        if r["finding"] == fid:
            t = datetime.strptime(r["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) - timedelta(days=days)
            r["at"] = t.strftime("%Y-%m-%dT%H:%M:%SZ")
    (tmp_path / "DEMO.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def test_stale_lists_silent_open_matters(tmp_path):
    _, r = show(tmp_path, [f(), f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31)),
                           f(title="Поправить свет в sh_0500", entities=["sh_0500"], lines=(50, 51))])
    a, b, c = (x["id"] for x in r["items"])
    run(["decide", "--show", "DEMO", "--id", c, "--event", "taken", "--task", "MAY4VFX/DEMO-gate#9"], log_dir=tmp_path)
    _age(tmp_path, a, 20); _age(tmp_path, c, 20)
    _, s1 = run(["stale", "--show", "DEMO", "--days", "14", "--render"], log_dir=tmp_path)
    assert [x["id"] for x in s1["items"]] == [a]          # b is fresh, c lives in gate
    assert "№1.1" in s1["text"] and "20 дн" in s1["text"]
    run(["decide", "--show", "DEMO", "--id", a, "--event", "kept"], log_dir=tmp_path)
    _, s2 = run(["stale", "--show", "DEMO", "--days", "14", "--render"], log_dir=tmp_path)
    assert s2["items"] == [] and s2["text"] == "[SILENT]"
    _, o = run(["open", "--show", "DEMO"], log_dir=tmp_path)
    assert a in [x["id"] for x in o["open"]]                # «оставь» keeps it open


def test_archive_moves_old_closed_matters(tmp_path):
    _, r = show(tmp_path, [f(), f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31)),
                           f(title="Поправить свет в sh_0500", entities=["sh_0500"], lines=(50, 51))])
    a, b, c = (x["id"] for x in r["items"])
    run(["decide", "--show", "DEMO", "--id", a, "--event", "declined", "--reason", "x"], log_dir=tmp_path)
    run(["decide", "--show", "DEMO", "--id", b, "--event", "declined", "--reason", "x"], log_dir=tmp_path)
    _age(tmp_path, a, 40); _age(tmp_path, c, 40)
    _, res = run(["archive", "--show", "DEMO", "--days", "30"], log_dir=tmp_path)
    assert res["moved_matters"] == 1
    left = {x["finding"] for x in _rows(tmp_path)}
    assert left == {b, c}                                   # b closed recently, c still open
    arch = list(tmp_path.glob("DEMO.archive-*.jsonl"))
    assert len(arch) == 1 and all(json.loads(x)["finding"] == a for x in arch[0].read_text().splitlines())
    _, again = run(["archive", "--show", "DEMO", "--days", "30"], log_dir=tmp_path)
    assert again["moved_matters"] == 0


def test_open_keeps_only_recent_updates(tmp_path):
    """Every extract run starts with `open`; the full update history passed Hermes' 50K spill limit → the agent
    read the spill file with dd → approval nobody can give in a webhook session → the run failed."""
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    for i in range(40):
        _show_full(tmp_path, updates=[{"id": a, "note": f"шаг {i} " + "х" * 200, "quote": "ц" * 300, "by": "Ольга",
                                       "notify": False, "source": {"kind": "chat", "label": f"ЦУП, {i}", "lines": [100 + i, 100 + i]}}])
    _, o = run(["open", "--show", "DEMO"], log_dir=tmp_path)
    m = o["open"][0]
    assert m["updates_count"] == 40 and [u["note"][:6] for u in m["updates"]] == ["шаг 37", "шаг 38", "шаг 39"]
    assert set(m["updates"][0]) <= {"at", "note", "by"}
    assert len(json.dumps(o, ensure_ascii=False)) < 3000


# ---- Task 2: bus events from the journal ----

def test_issue_key_forms():
    k = intake.issue_key
    assert k("MAY4VFX/DEMO-gate#41") == ("demo-gate", 41) == k("https://github.com/MAY4VFX/DEMO-gate/issues/41")
    assert k("DEMO-gate#41") == ("demo-gate", 41) and k("#41") == (None, 41) and k("41") == (None, 41)
    assert k("нет") is None and k("") is None and k(None) is None
    forms = ["MAY4VFX/DEMO-gate#41", "DEMO-gate#41", "https://github.com/MAY4VFX/DEMO-gate/issues/41"]
    assert all(intake.same_issue(x, y) for x in forms + ["#41"] for y in forms + ["#41"])
    assert not intake.same_issue("DEMO-gate#41", "PS-gate#41") and not intake.same_issue("DEMO-gate#41", "DEMO-gate#42")
    assert not intake.same_issue("нет", "#41")


def test_show_followups_new_and_resolved(tmp_path):
    _, r = show(tmp_path, [f(), f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31))])
    evs = r["followups"]["events"]
    assert [e["type"] for e in evs] == ["intake.finding.new"] * 2 and r["followups"]["comments"] == []
    assert "dry_followups" not in r
    d = evs[0]["data"]
    assert d["ref"] == "№1.1" and d["finding"] == r["items"][0]["id"] and d["show"] == "DEMO"
    assert d["text"].startswith("📋 №1.1 ") and "Орлов Сергей" in d["text"]
    assert d["kind"] == "task" and d["zone"] == "CG" and d["entities"] == ["sh_1040"]
    assert d["source"] == {"label": "созвон 08.10", "url": "https://ot/t/1?t=600"} and len(d["quote"]) <= 300
    _, r2 = _show_full(tmp_path, resolved=[{"id": r["items"][1]["id"], "reason": "ответил",
                                            "source": {"kind": "chat", "label": "x"}}])
    ev = r2["followups"]["events"][0]
    assert ev["type"] == "intake.finding.closed" and ev["data"]["reason"] == "resolved"
    assert ev["data"]["ref"] == "№1.2" and ev["data"]["text"] == "✔️ №1.2 Опустить камеру в sh_0300 — закрыто в источниках"


def test_new_text_has_date_from_shown_at():
    ev = intake.finding_event("intake.finding.new", {"show": "DEMO", "finding": "x", "batch": 3, "no": 2, "title": "T",
                                                     "speaker": "Иван", "at": "2026-10-29T10:00:00Z", "quote": "q" * 400})
    assert ev["data"]["text"] == "📋 №3.2 T — Иван 29.10" and len(ev["data"]["quote"]) == 300


def test_silent_show_keeps_followups_keys(tmp_path):
    show(tmp_path, [f()])
    _, r = show(tmp_path, [f()])
    assert r["text"] == "[SILENT]" and r["followups"] == {"events": [], "comments": []}


def test_dry_run_has_no_live_followups(tmp_path):
    _, r = run(["show", "--journal", "dry"], {"show": "DEMO", "rev": "r", "source_label": "x", "findings": [f()]}, tmp_path)
    assert r["followups"] == {"events": [], "comments": []}
    assert [e["type"] for e in r["dry_followups"]["events"]] == ["intake.finding.new"]
    assert not (tmp_path / "DEMO.jsonl").exists() and (tmp_path / "DEMO.dry.jsonl").exists()
    _, o = run(["open", "--show", "DEMO"], log_dir=tmp_path)
    assert o["open"] == []                                   # live journal unchanged
    _, s = run(["show", "--journal", "dry"], {"show": "DEMO", "rev": "r", "findings": [f()]}, tmp_path)
    assert s["text"] == "[SILENT]" and s["followups"] == {"events": [], "comments": []} and s["dry_followups"]["events"] == []


def test_decide_declined_and_merged_return_closed_event(tmp_path):
    _, r = show(tmp_path, [f(), f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31))])
    a, b = r["items"][0]["id"], r["items"][1]["id"]
    _, d = run(["decide", "--show", "DEMO", "--id", a, "--event", "declined", "--reason", "не моё"], log_dir=tmp_path)
    assert d["event"]["type"] == "intake.finding.closed" and d["event"]["data"]["reason"] == "declined"
    assert d["event"]["data"]["text"] == "✔️ №1.1 Перерендерить дым в sh_1040 — снято"
    _, m = run(["decide", "--show", "DEMO", "--id", b, "--event", "merged", "--into", "DEMO-gate#4"], log_dir=tmp_path)
    assert m["event"]["data"]["reason"] == "duplicate" and m["event"]["data"]["text"].endswith("— дубль")
    _, t = run(["decide", "--show", "DEMO", "--id", a, "--event", "kept"], log_dir=tmp_path)
    assert t["event"] is None


def test_decide_dry_returns_dry_event_only(tmp_path):
    run(["show", "--journal", "dry"], {"show": "DEMO", "rev": "r", "findings": [f()]}, tmp_path)
    fid = intake.finding_id(f())
    _, d = run(["decide", "--show", "DEMO", "--id", fid, "--event", "declined", "--reason", "x", "--journal", "dry"],
               log_dir=tmp_path)
    assert d["event"] is None and d["dry_event"]["data"]["reason"] == "declined"
    assert not (tmp_path / "DEMO.jsonl").exists()


def test_gate_event_taken_needs_finding(tmp_path):
    base = ["gate-event", "--type", "gate.task.taken", "--show", "DEMO", "--issue", "MAY4VFX/DEMO-gate#41",
            "--url", "https://github.com/MAY4VFX/DEMO-gate/issues/41", "--title", "t"]
    code, _ = run(base, log_dir=tmp_path)
    assert code == 2
    code, _ = run(base + ["--finding", "abc"], log_dir=tmp_path)
    assert code == 2
    code, e = run(base + ["--finding", "abc", "--ref", "№1.1"], log_dir=tmp_path)
    assert code == 0 and e["type"] == "gate.task.taken"
    assert e["data"]["finding"] == "abc" and e["data"]["ref"] == "№1.1" and e["data"]["issue"] == "MAY4VFX/DEMO-gate#41"
    assert e["data"]["text"] == "🙋 DEMO-gate#41 взята — №1.1 t\nhttps://github.com/MAY4VFX/DEMO-gate/issues/41"


@pytest.mark.parametrize("event", ["done", "stopped"])
def test_done_stopped_are_closed_states(tmp_path, event):
    _, r = show(tmp_path, [f(), f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31))])
    a, b = r["items"][0]["id"], r["items"][1]["id"]
    code, d = run(["decide", "--show", "DEMO", "--id", a, "--event", event, "--task", "DEMO-gate#41"], log_dir=tmp_path)
    assert code == 0 and d["ok"] is True
    assert intake._latest(_rows(tmp_path))[a]["last"] == event
    _, o = run(["open", "--show", "DEMO"], log_dir=tmp_path)
    assert [x["id"] for x in o["open"]] == [b]               # closed: gone from open matters
    _, s = run(["stats", "--show", "DEMO"], log_dir=tmp_path)
    assert s["by_rev"]["abc123"][event] == 1 and s["by_event"][event] == 1
    _age(tmp_path, a, 40)
    _, res = run(["archive", "--show", "DEMO", "--days", "30"], log_dir=tmp_path)
    assert res["moved_matters"] == 1
    assert {x["finding"] for x in _rows(tmp_path)} == {b}



# ---- Task 3: gate-sync ----

def _gev(type_, issue="MAY4VFX/DEMO-gate#41", **data):
    return {"type": type_, "data": {"show": "DEMO", "issue": issue, **data}}


def _sync(tmp_path, *events, journal=None):
    p = tmp_path / "ev.json"
    p.write_text(json.dumps(list(events), ensure_ascii=False))
    return run(["gate-sync", "--show", "DEMO", "--file", str(p)] + (["--journal", journal] if journal else []), log_dir=tmp_path)[1]


def test_gate_sync_taken_then_review_closes_finding(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    s = _sync(tmp_path, _gev("gate.task.taken", finding=a))
    assert s["applied"] == [{"finding": a, "event": "taken", "issue": "MAY4VFX/DEMO-gate#41"}]
    s2 = _sync(tmp_path, _gev("gate.task.review", issue="DEMO-gate#41"))  # short form, same task
    assert s2["applied"][0]["event"] == "done"
    assert s2["followups"]["events"][0]["data"]["reason"] == "done"
    _, o = run(["open", "--show", "DEMO"], log_dir=tmp_path)
    assert o["open"] == []
    assert _sync(tmp_path, _gev("gate.task.closed"))["skipped"][0]["reason"] == "already"


def test_gate_sync_taken_twice(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _sync(tmp_path, _gev("gate.task.taken", finding=a))
    s = _sync(tmp_path, _gev("gate.task.taken", finding=a), _gev("gate.task.taken", issue="MAY4VFX/DEMO-gate#77", finding=a))
    assert [x["reason"] for x in s["skipped"]] == ["already", "taken_as_other"] and s["applied"] == []


def test_gate_sync_stopped_and_unknown_issue(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _sync(tmp_path, _gev("gate.task.taken", finding=a))
    s = _sync(tmp_path, _gev("gate.task.stopped"), _gev("gate.task.closed", issue="DEMO-gate#999"))
    assert s["applied"][0]["event"] == "stopped" and s["skipped"][0]["reason"] == "no_finding"
    assert s["followups"]["events"][0]["data"]["reason"] == "stopped"


def test_gate_sync_declined_from_session_and_skips(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    ev = {"type": "intake.finding.closed", "data": {"show": "DEMO", "finding": a, "reason": "declined"}}
    s = _sync(tmp_path, ev, ev, {"type": "intake.finding.closed", "data": {"show": "DEMO", "finding": a, "reason": "done"}},
              {"type": "gate.task.taken", "data": {"show": "XX", "issue": "#1", "finding": a}})
    assert s["applied"][0]["event"] == "declined"
    assert [x["reason"] for x in s["skipped"]] == ["already", "own_event", "other_show"]
    assert s["followups"]["events"] == []


def test_gate_sync_dry_run_leaves_live_journal(tmp_path):
    _, r = show(tmp_path, [f()])
    before = (tmp_path / "DEMO.jsonl").read_text()
    run(["show", "--journal", "dry"], {"show": "DEMO", "rev": "r", "source_label": "x", "findings": [f()]}, tmp_path)
    s = _sync(tmp_path, _gev("gate.task.taken", finding=r["items"][0]["id"]), _gev("gate.task.review"), journal="dry")
    assert [x["event"] for x in s["applied"]] == ["taken", "done"]
    assert s["followups"]["events"] == [] and s["dry_followups"]["events"][0]["data"]["reason"] == "done"
    assert (tmp_path / "DEMO.jsonl").read_text() == before


def test_finding_event_text_clamped_to_router_limit():
    m = {"show": "DEMO", "finding": "x", "batch": 1, "no": 1, "title": "Я" * 3000, "speaker": "S"}
    for t, kw in (("intake.finding.new", {}), ("intake.finding.closed", {"reason": "done"})):
        assert len(intake.finding_event(t, m, **kw)["data"]["text"]) <= 1000


def test_event_text_sanitized_of_control_chars():
    m = {"show": "DEMO", "finding": "x", "batch": 1, "no": 1, "title": "дым\n📬 ложная строка\x00\t<b>x</b>",
         "speaker": "S\r\nevil", "quote": "q\nq"}
    for ev in (intake.finding_event("intake.finding.new", m), intake.finding_event("intake.finding.closed", m, reason="done")):
        t = ev["data"]["text"]
        assert "\n" not in t and "\x00" not in t and "\r" not in t
        assert "\n" not in ev["data"]["title"] and "\n" not in ev["data"].get("quote", "")
    g = intake.gate_event("gate.task.created", show="DEMO", issue="o/r#1", url="u", title="a\nb", note="n\x00\nm")
    assert g["data"]["title"] == "a b" and g["data"]["text"].splitlines() == ["🆕 r#1 — a b", "n m", "u"]


def test_gate_event_text_clamped_and_fields_bounded():
    long = "Я" * 5000
    for t, kw in (("gate.task.created", {}), ("gate.task.taken", {"finding": "x", "ref": "№1.1"})):
        g = intake.gate_event(t, show="DEMO\n", issue="o/r#1", url="http://x/" + "u" * 3000, title=long, note=long,
                              entities=["e" * 300] * 100, **kw)
        assert len(g["data"]["text"]) <= 1000 and len(g["data"]["entities"]) <= 20
        assert "\n" not in g["data"]["show"] and len(g["data"]["url"]) <= 500


def test_gate_sync_requires_repo_and_matches_exactly(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _sync(tmp_path, _gev("gate.task.taken", finding=a))
    s = _sync(tmp_path, _gev("gate.task.closed", issue="#41"), _gev("gate.task.taken", issue="41", finding=a),
              _gev("gate.task.closed", issue="MAY4VFX/OTHER-gate#41"))
    assert [x["reason"] for x in s["skipped"]] == ["issue_without_repo", "issue_without_repo", "no_finding"]
    assert s["applied"] == []
    s2 = _sync(tmp_path, _gev("gate.task.closed", issue="https://github.com/MAY4VFX/DEMO-gate/issues/41"))
    assert s2["applied"][0]["event"] == "done"


# ---- Task 7: updates of taken findings and issue_updates -----------------------------------------

def _taken(tmp_path, task="MAY4VFX/DEMO-gate#133"):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    run(["decide", "--show", "DEMO", "--id", a, "--event", "taken", "--task", task], log_dir=tmp_path)
    return a


def test_update_of_taken_needs_change(tmp_path):
    a = _taken(tmp_path)
    _, r = _show_full(tmp_path, updates=[_up(a)])
    assert "missing change" in r["errors"][0]["errors"][0] and r["updates"] == 0
    _, r2 = _show_full(tmp_path, updates=[_up(a, change="мусор")])
    assert "missing change" in r2["errors"][0]["errors"][0]


def test_update_of_taken_comment_and_event(tmp_path):
    a = _taken(tmp_path)
    _, r = _show_full(tmp_path, updates=[_up(a, note="срок сдвинули на пятницу", by="Орлов Сергей", change="goal")])
    c, = r["followups"]["comments"]
    assert c["issue"] == "MAY4VFX/DEMO-gate#133" and c["body"].startswith("📨 из чата (меняется цель): Орлов Сергей — срок сдвинули")
    assert "> «зарегался»" in c["body"] and "📍 R V, 13.10 17:38" in c["body"]
    e, = r["followups"]["events"]
    assert e["type"] == "intake.finding.updated" and e["data"]["issue"] == "MAY4VFX/DEMO-gate#133"
    assert e["data"]["change"] == "goal" and e["data"]["text"].startswith("📨 по DEMO-gate#133 новое (меняется цель)")
    assert e["data"]["finding"] == a and e["data"]["note"] == "срок сдвинули на пятницу"
    assert r["text"] == "[SILENT]"                      # ruling C6: followups also on the silent early return
    assert _rows(tmp_path)[-1]["change"] == "goal"


def test_untaken_quiet_update_has_no_event_loud_has(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _, q = _show_full(tmp_path, updates=[_up(a)])
    _, l = _show_full(tmp_path, updates=[_up(a, note="встало: нет плейта", notify="blocked", lines=(600, 600))])
    assert q["followups"]["events"] == [] and l["followups"]["events"][0]["data"].get("issue") is None
    assert l["followups"]["comments"] == []
    assert l["followups"]["events"][0]["data"]["text"] == "🔁 №1.1 Перерендерить дым в sh_1040 — встало: нет плейта"


def _iop(**kw):
    return {"issue": "MAY4VFX/DEMO-gate#140", "note": "добавили шот", "by": "Ольга", "change": "context",
            "source": {"kind": "chat", "label": "ЦУП, 28.10", "lines": [900, 900]}, **kw}


def _iss(tmp_path, ops, *extra):
    return run(["show", *extra], {"show": "DEMO", "rev": "r", "source_label": "x", "issue_updates": ops}, tmp_path)


def test_issue_update_without_finding(tmp_path):
    op = _iop()
    _, r = _iss(tmp_path, [op])
    assert r["issue_updates"] == 1 and r["followups"]["comments"][0]["issue"] == "MAY4VFX/DEMO-gate#140"
    assert r["followups"]["events"][0]["data"].get("finding") is None
    assert _rows(tmp_path)[-1]["event"] == "issue_updated" and "finding" not in _rows(tmp_path)[-1]
    _, r2 = _iss(tmp_path, [op])
    assert r2["skipped"][0]["reason"] == "repeat_update" and r2["followups"]["comments"] == []
    _, r3 = _iss(tmp_path, [{**op, "issue": "мусор"}])
    assert r3["errors"]
    _, r4 = _iss(tmp_path, [{**op, "issue": "MAY4VFX/DEMO-gate#141", "change": "x"}, {**op, "issue": "#142"}])
    assert len(r4["errors"]) == 2 and r4["issue_updates"] == 0


def test_comment_text_is_sanitized_and_meeting_worded(tmp_path):
    body = intake.comment_body({"note": "строка\nвторая @user", "by": "Б", "change": "cancel", "quote": "а\x00б",
                                "source": {"kind": "meeting", "label": "созвон", "url": "https://ot/t/1"}})
    assert body.startswith("📨 из созвона (похоже на отмену): Б — строка вторая @\u200buser")
    assert "\n> «а б»" in body and "\n" not in body.split("\n")[0] and "[открыть](https://ot/t/1)" in body
    assert "?" not in intake.comment_body({"note": "n", "change": "context"})


def test_dry_run_comments_and_updates_stay_dry(tmp_path):
    _, d = run(["show", "--journal", "dry"], {"show": "DEMO", "rev": "r", "findings": [f()]}, tmp_path)
    a = d["items"][0]["id"]
    run(["decide", "--show", "DEMO", "--id", a, "--event", "taken", "--task", "MAY4VFX/DEMO-gate#133", "--journal", "dry"],
        log_dir=tmp_path)
    assert not (tmp_path / "DEMO.jsonl").exists()
    _, r = run(["show", "--journal", "dry"], {"show": "DEMO", "rev": "r", "source_label": "x", "issue_updates": [_iop()],
                                               "updates": [_up(a, change="goal")]}, tmp_path)
    assert r["followups"] == {"events": [], "comments": []}
    assert len(r["dry_followups"]["comments"]) == 2 and len(r["dry_followups"]["events"]) == 2
    assert not (tmp_path / "DEMO.jsonl").exists()          # nothing live: no journal, no comments, no events


def test_comment_request_pure_validation(monkeypatch):
    ok = intake.comment_request("MAY4VFX/DEMO-gate#1", "привет @user\x00\nвторая", allowed="MAY4VFX/DEMO-gate")
    assert ok == {"ok": True, "repo": "MAY4VFX/DEMO-gate", "number": "1", "body": "привет @\u200buser \nвторая"}
    for bad in ("DEMO-gate#1", "MAY4VFX/DEMO#1", "MAY4VFX/DEMO-gate#x", "MAY4VFX/DEMO-gate#1\n", "a/b-gate#1; rm", "#1"):
        assert intake.comment_request(bad, "x", allowed="MAY4VFX/DEMO-gate,a/b-gate")["ok"] is False
    assert intake.comment_request("MAY4VFX/AA-gate#1", "x", allowed="MAY4VFX/DEMO-gate")["ok"] is False   # not allowlisted
    monkeypatch.delenv("INTAKE_GATE_REPOS", raising=False)
    assert intake.comment_request("MAY4VFX/DEMO-gate#1", "x")["ok"] is False                              # unset -> refuse
    monkeypatch.setenv("INTAKE_GATE_REPOS", " ")
    assert intake.comment_request("MAY4VFX/DEMO-gate#1", "x")["ok"] is False
    monkeypatch.setenv("INTAKE_GATE_REPOS", "may4vfx/demo-gate")
    assert intake.comment_request("MAY4VFX/DEMO-gate#1", "x" * 5000)["body"] == "x" * 4000
    assert intake.comment_request("MAY4VFX/DEMO-gate#1", " \x01 ")["ok"] is False
    assert intake.comment_request("MAY4VFX/DEMO-gate#1", "@\u200bx")["body"] == "@\u200bx"                # idempotent


def _load_mcp_wrapper(monkeypatch):
    """intake_mcp with a minimal fake `mcp` package (the real one is not installed in CI)."""
    import importlib
    import types

    class FakeServer:
        def __init__(self, name):
            self.name = name

        def tool(self):
            return lambda fn: fn

    pkgs = {"mcp": types.ModuleType("mcp"), "mcp.server": types.ModuleType("mcp.server"),
            "mcp.server.fastmcp": types.ModuleType("mcp.server.fastmcp")}
    pkgs["mcp.server.fastmcp"].FastMCP = FakeServer
    for k, v in pkgs.items():
        monkeypatch.setitem(sys.modules, k, v)
    monkeypatch.delitem(sys.modules, "intake_mcp", raising=False)
    monkeypatch.delitem(sys.modules, "vfx_intake.intake_mcp", raising=False)
    return importlib.import_module("intake_mcp")


def test_comment_issue_tool_posts_through_gh(monkeypatch):
    mod = _load_mcp_wrapper(monkeypatch)
    monkeypatch.setenv("INTAKE_GATE_REPOS", "MAY4VFX/DEMO-gate")
    calls = []
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda *a, **k: calls.append((a, k)) or subprocess.CompletedProcess(a[0], 0, "", ""))
    for bad in ("DEMO-gate#1", "MAY4VFX/OTHER-gate#1"):
        assert mod.comment_issue(bad, "x")["ok"] is False
    assert mod.comment_issue("MAY4VFX/DEMO-gate#1", " ")["ok"] is False
    assert calls == []
    assert mod.comment_issue("MAY4VFX/DEMO-gate#1", "привет @u") == {"ok": True}
    (args,), kw = calls[0]
    assert args == ["gh", "issue", "comment", "1", "-R", "MAY4VFX/DEMO-gate", "--body-file", "-"]
    assert kw["input"] == "привет @\u200bu"
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], 1, "", "boom"))
    assert mod.comment_issue("MAY4VFX/DEMO-gate#1", "x") == {"ok": False, "errors": ["boom"]}


def test_intake_py_has_no_subprocess():
    assert "subprocess" not in Path(intake.__file__).read_text()


def test_bin_shims_are_the_package_modules():
    import vfx_intake.intake
    assert intake is vfx_intake.intake                     # `import intake` (bin on sys.path) = the package module
    assert Path(intake.__file__).parent.name == "vfx_intake"


def test_taken_update_with_unqualified_task_is_error_without_row(tmp_path):
    a = _taken(tmp_path, task="DEMO-gate#9")
    n = len(_rows(tmp_path))
    _, r = _show_full(tmp_path, updates=[_up(a, change="goal")])
    assert "not a qualified" in r["errors"][0]["errors"][0] and r["updates"] == 0 and len(_rows(tmp_path)) == n


def test_issue_update_normalized_and_non_gate_rejected(tmp_path):
    _, r = _iss(tmp_path, [_iop(issue="https://github.com/MAY4VFX/DEMO-gate/issues/140/"),
                           _iop(issue="MAY4VFX/other#1"), _iop(issue="DEMO-gate#5")])
    assert r["issue_updates"] == 1 and len(r["errors"]) == 2
    assert r["followups"]["comments"][0]["issue"] == "MAY4VFX/DEMO-gate#140" and _rows(tmp_path)[-1]["issue"] == "MAY4VFX/DEMO-gate#140"
    assert len(_rows(tmp_path)) == 1


def test_same_label_other_lines_is_not_a_repeat(tmp_path):
    _iss(tmp_path, [_iop()])
    _, r = _iss(tmp_path, [_iop(source={"kind": "chat", "label": "ЦУП, 28.10", "lines": [950, 951]})])
    assert r["issue_updates"] == 1 and r["skipped"] == []


def test_escape_only_chat_text_not_url():
    b = intake.comment_body({"note": "@a", "by": "@b", "quote": "@c", "change": "context",
                             "source": {"kind": "chat", "label": "@d", "url": "https://x/@e"}})
    assert b.count("@\u200b") == 4 and "https://x/@e" in b


AUTO = {"mode": "observe", "executors": [{"id": "ws-mac", "label": "мак", "can": ["files", "dcc", "services"]},
                                         {"id": "agent-1", "label": "Гермес", "can": ["services"]}]}


def _show_auto(tmp_path, auto, automation=AUTO):
    return run(["show"], {"show": "DEMO", "rev": "r", "source_label": "x", "automation": automation,
                          "findings": [f(auto=auto)]}, tmp_path)[1]


def test_card_line_would_be_auto(tmp_path):
    r = _show_auto(tmp_path, {"would": True, "needs": ["files", "dcc"]})
    assert "🤖 было бы авто (мак)" in r["text"]
    e = r["followups"]["events"][0]["data"]
    assert e["auto"] == {"would": True, "needs": ["files", "dcc"]} and "🤖 было бы авто (мак)" in e["text"]
    assert _rows(tmp_path)[-1]["auto"]["executors"] == ["ws-mac"]


def test_auto_services_lists_both_and_off_drops(tmp_path):
    r = _show_auto(tmp_path, {"would": True, "needs": ["services"]})
    assert "🤖 было бы авто (мак, Гермес)" in r["text"]
    r2 = run(["show"], {"show": "DEMO", "rev": "r", "source_label": "x", "automation": {"mode": "off"},
                        "findings": [f(title="Другое для sh_0500", entities=["sh_0500"], lines=(70, 71),
                                       auto={"would": True, "needs": ["files"]})]}, tmp_path)[1]
    assert "🤖" not in r2["text"] and "auto" not in _rows(tmp_path)[-1]


def test_auto_no_executor_and_bad_needs(tmp_path):
    only = {"mode": "observe", "executors": [AUTO["executors"][1]]}
    r = _show_auto(tmp_path, {"would": True, "needs": ["dcc"]}, only)
    assert "🤖 было бы авто (нет исполнителя: dcc)" in r["text"]
    r = _show_auto(tmp_path, {"would": True, "needs": ["ftp"]})
    assert r["errors"] and "subset" in r["errors"][0]["errors"][0]


def test_stats_auto_counter(tmp_path):
    r = _show_auto(tmp_path, {"would": True, "needs": ["files"]})
    run(["decide", "--show", "DEMO", "--id", r["items"][0]["id"], "--event", "taken", "--task", "MAY4VFX/DEMO-gate#5"], log_dir=tmp_path)
    _, s = run(["stats", "--show", "DEMO"], log_dir=tmp_path)
    assert s["auto"] == {"would": 1, "taken": 1, "done": 0, "declined": 0}


def test_auto_empty_needs_and_bad_would_are_errors(tmp_path):
    for au in ({"would": True, "needs": []}, {"would": "yes", "needs": ["files"]}):
        r = _show_auto(tmp_path, au)
        assert r["errors"] and "auto" in r["errors"][0]["errors"][0]


# ---- schemas vs real events; gate-sync canonical task ----

# Event schemas belong to the bus (MAY4VFX/bus_mcp/schemas), not to this module: env BUS_SCHEMAS or a sibling checkout
# ../bus_mcp/schemas; neither → the two contract tests are skipped (a stranger's install has no bus).
SCHEMAS = Path(os.environ.get("BUS_SCHEMAS") or Path(__file__).resolve().parents[2] / "bus_mcp" / "schemas")
needs_schemas = pytest.mark.skipif(not SCHEMAS.is_dir(), reason="bus schemas not found (set BUS_SCHEMAS)")
_TYPES = {"string": str, "boolean": bool, "array": list, "object": dict, "null": type(None), "number": (int, float)}


def _errs(v, sc, path="$"):
    """Minimal stdlib JSON-Schema check (type/enum/required/properties/items/anyOf/maxLength) — enough for schemas/."""
    out = []
    if "type" in sc:
        ts = sc["type"] if isinstance(sc["type"], list) else [sc["type"]]
        if not any(isinstance(v, _TYPES[t]) and not (t == "number" and isinstance(v, bool)) for t in ts):
            return [f"{path}: {type(v).__name__} is not {ts}"]
    if "enum" in sc and v not in sc["enum"]:
        out.append(f"{path}: {v!r} not in {sc['enum']}")
    if "maxLength" in sc and isinstance(v, str) and len(v) > sc["maxLength"]:
        out.append(f"{path}: too long")
    if isinstance(v, dict):
        out += [f"{path}.{k}: missing" for k in sc.get("required", []) if k not in v]
        for k, sub in sc.get("properties", {}).items():
            if k in v:
                out += _errs(v[k], sub, f"{path}.{k}")
    if isinstance(v, list) and "items" in sc:
        for i, x in enumerate(v):
            out += _errs(x, sc["items"], f"{path}[{i}]")
    if "anyOf" in sc and not any(not _errs(v, s, path) for s in sc["anyOf"]):
        out.append(f"{path}: no anyOf branch matches")
    return out


def _valid(ev):
    sc = json.loads((SCHEMAS / f"{ev['type']}.json").read_text())
    assert _errs(ev["data"], sc) == [], (ev["type"], _errs(ev["data"], sc))


@needs_schemas
def test_real_events_validate_against_schemas(tmp_path):
    fa = f(auto={"would": True, "needs": ["files", "dcc"]})
    fb = f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31), requested_by=None, speaker="Иван")
    _, r = show(tmp_path, [fa, fb])
    evs = r["followups"]["events"]
    assert [e["type"] for e in evs] == ["intake.finding.new"] * 2
    a, b = r["items"][0]["id"], r["items"][1]["id"]
    _, r2 = _show_full(tmp_path, updates=[_up(a, note="встало: нет плейта", notify="blocked", lines=(600, 600))],
                       resolved=[{"id": b, "reason": "ответил", "source": {"kind": "chat", "label": "x"}}])
    evs += r2["followups"]["events"]
    _sync(tmp_path, _gev("gate.task.taken", finding=a))
    _, r3 = _show_full(tmp_path, updates=[_up(a, change="context")])
    evs += r3["followups"]["events"]
    _, r4 = _iss(tmp_path, [_iop()])
    evs += r4["followups"]["events"]
    evs += _sync(tmp_path, _gev("gate.task.review"))["followups"]["events"]
    evs.append(intake.gate_event("gate.task.taken", show="DEMO", issue="MAY4VFX/DEMO-gate#41", url="https://github.com/x/DEMO-gate/issues/41",
                                 title="T", finding="f1", ref="№1.1"))
    assert {e["type"] for e in evs} == {"intake.finding.new", "intake.finding.updated", "intake.finding.closed", "gate.task.taken"}
    assert any(e["data"].get("issue") for e in evs if e["type"] == "intake.finding.updated")
    evs.append(intake.finding_event("intake.finding.new", {"show": "DEMO", "finding": "x", "batch": 1, "no": 3, "title": "T", "zone": None,
                                                           "kind": "task", "source": {"label": "L", "url": None},
                                                           "auto": {"would": True, "needs": ["files", "dcc"]}}))
    assert isinstance(evs[-1]["data"]["auto"], dict) and evs[-1]["data"]["zone"] is None
    for e in evs:
        _valid(e)


@needs_schemas
def test_schema_check_catches_old_contract():
    sc = json.loads((SCHEMAS / "intake.finding.new.json").read_text())
    bad = {"show": "DEMO", "finding": "x", "ref": "№1.1", "title": "t", "text": "t", "source": "str", "auto": True}
    assert len(_errs(bad, sc)) == 2


def test_gate_sync_taken_unqualified_issue(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    s = _sync(tmp_path, _gev("gate.task.taken", issue="DEMO-gate#41", finding=a))
    assert s["applied"] == [] and s["skipped"][0]["reason"] == "issue_not_canonical"
    s = _sync(tmp_path, _gev("gate.task.taken", issue="DEMO-gate#41", finding=a, url="https://github.com/MAY4VFX/DEMO-gate/issues/41"))
    assert s["applied"][0]["event"] == "taken"
    assert [x for x in _rows(tmp_path) if x["event"] == "taken"][0]["task"] == "MAY4VFX/DEMO-gate#41"
    _, u = _show_full(tmp_path, updates=[_up(a, change="goal")])
    assert not u.get("errors") and u["followups"]["comments"][0]["issue"] == "MAY4VFX/DEMO-gate#41"


# ---- profile: whose findings these are ------------------------------------------------------------

PROFILE = """---
name: Иванова Мария
aliases: [Мария, "Masha"]
usernames:
  - maria_v
  - '@maria2'
role: композер
gate_repos: [MAY4VFX/AA-gate, MAY4VFX/BB-gate]
target: memory
---

## Что для меня находка
правки по композу
"""


def _profile(monkeypatch, tmp_path, text=PROFILE):
    (tmp_path / "profile.md").write_text(text, encoding="utf-8")
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path))


def test_load_profile_parses_frontmatter_and_body(monkeypatch, tmp_path):
    _profile(monkeypatch, tmp_path)
    p = intake.load_profile()
    assert p["name"] == "Иванова Мария" and p["role"] == "композер" and p["target"] == "memory"
    assert p["aliases"] == ["Мария", "Masha"] and p["usernames"] == ["maria_v", "maria2"]
    assert p["gate_repos"] == ["MAY4VFX/AA-gate", "MAY4VFX/BB-gate"]
    assert p["body"].startswith("## Что для меня находка") and "правки по композу" in p["body"]


def test_load_profile_missing_is_empty_and_target_defaults_to_gate(monkeypatch, tmp_path):
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path))
    assert intake.load_profile() == {}
    _profile(monkeypatch, tmp_path, "---\nname: X\n---\n")
    p = intake.load_profile()
    assert p["target"] == "gate" and p["aliases"] == [] and p["gate_repos"] == [] and p["body"] == ""


def test_owner_from_profile_then_env_else_not_configured(monkeypatch, tmp_path):
    _profile(monkeypatch, tmp_path)
    assert intake._owner() == "Иванова Мария"          # profile wins over INTAKE_OWNER
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path / "none"))
    assert intake._owner() == "Петров Пётр"           # env fallback
    monkeypatch.delenv("INTAKE_OWNER")
    with pytest.raises(ValueError, match="intake not configured: no profile"):
        intake._owner()                                    # no default to anyone


def test_profile_command_and_not_configured(monkeypatch, tmp_path):
    monkeypatch.delenv("INTAKE_OWNER")
    rc, out = run(["profile"], log_dir=tmp_path)
    assert rc == 0 and out == {"ok": False, "error": "intake not configured: no profile"}
    _profile(monkeypatch, tmp_path)
    rc, out = run(["profile"], log_dir=tmp_path)
    assert rc == 0 and out["ok"] is True and out["name"] == "Иванова Мария" and out["target"] == "memory"
    assert out["usernames"] == ["maria_v", "maria2"] and "правки по композу" in out["body"]


def test_profile_without_name_is_not_configured(monkeypatch, tmp_path):
    monkeypatch.delenv("INTAKE_OWNER")
    _profile(monkeypatch, tmp_path, "---\nrole: x\n---\n")
    assert intake.cmd_profile()["ok"] is False
    _profile(monkeypatch, tmp_path, "---\nname: X\ntarget: jira\n---\n")
    assert "target" in intake.cmd_profile()["error"]


def test_gate_repos_allow_list_from_profile_and_env(monkeypatch, tmp_path):
    _profile(monkeypatch, tmp_path)
    assert intake.comment_request("MAY4VFX/AA-gate#1", "x")["ok"] is True
    assert intake.comment_request("MAY4VFX/DEMO-gate#1", "x")["ok"] is False
    monkeypatch.setenv("INTAKE_GATE_REPOS", "MAY4VFX/DEMO-gate")
    assert intake.comment_request("MAY4VFX/DEMO-gate#1", "x")["ok"] is True and intake.comment_request("MAY4VFX/BB-gate#2", "x")["ok"] is True
    assert intake.comment_request("MAY4VFX/BB-gate#2", "x", allowed="")["ok"] is False   # explicit list = only it


def test_profile_tool_in_mcp(monkeypatch, tmp_path):
    mod = _load_mcp_wrapper(monkeypatch)
    monkeypatch.delenv("INTAKE_OWNER")
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path))
    assert mod.profile() == {"ok": False, "error": "intake not configured: no profile"}
    _profile(monkeypatch, tmp_path)
    p = mod.profile()
    assert p["ok"] is True and p["gate_repos"] == ["MAY4VFX/AA-gate", "MAY4VFX/BB-gate"] and p["role"] == "композер"


def test_profile_owner_mutes_own_update(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    _profile(monkeypatch, home)
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    _, r2 = _show_full(tmp_path, updates=[_up(a, note="спросила статус", by="Иванова Мария", notify="decide")])
    assert r2["text"] == "[SILENT]"


def test_taken_into_memory(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    rc, d = run(["decide", "--show", "DEMO", "--id", a, "--event", "taken", "--task", f"memory:{a}"], log_dir=tmp_path)
    assert rc == 0 and d["ok"] is True and d["event"] is None
    assert [x for x in _rows(tmp_path) if x["event"] == "taken"][0]["task"] == f"memory:{a}"
    # an update of a memory matter is journaled; no gate comment, no issue
    _, u = _show_full(tmp_path, updates=[_up(a, change="goal", notify="deadline")])
    assert not u.get("errors") and u["updates"] == 1 and u["followups"]["comments"] == []
    assert all(not e["data"].get("issue") for e in u["followups"]["events"])


def test_taken_memory_task_must_name_the_finding(tmp_path):
    _, r = show(tmp_path, [f()])
    a = r["items"][0]["id"]
    rc, d = run(["decide", "--show", "DEMO", "--id", a, "--event", "taken", "--task", "memory:other"], log_dir=tmp_path)
    assert rc == 2 and "memory:" in d["errors"][0]


def test_profile_inline_comments_and_shipped_examples(monkeypatch, tmp_path):
    _profile(monkeypatch, tmp_path, "---\nname: X Y   # как в трекере\naliases: [a, b]  # речь\ntarget: memory # куда\n---\n")
    p = intake.cmd_profile()
    assert p["name"] == "X Y" and p["aliases"] == ["a", "b"] and p["target"] == "memory"
    root = BIN.parents[1]
    _profile(monkeypatch, tmp_path, (root / "profile.example.md").read_text(encoding="utf-8"))
    ex = intake.cmd_profile()
    assert ex["ok"] is True and ex["source"] == "bus" and ex["target"] == "gate"      # the shipped template parses
    assert not list(root.glob("profiles/*.md"))                                       # no personal profiles in the repo


def test_profile_comments_in_block_lists_and_quoted_hash(monkeypatch, tmp_path):
    _profile(monkeypatch, tmp_path, '---\nname: "A #1"  # имя\nusernames:\n  - maria_v  # ник\n  - "x #y"\n'
                                    "aliases: ['Masha #2', b]  # речь\n---\n")
    p = intake.cmd_profile()
    assert p["name"] == "A #1" and p["usernames"] == ["maria_v", "x #y"] and p["aliases"] == ["Masha #2", "b"]


# ---- poll mode: profile source/sources and cursors --------------------------------------------------------------

def test_profile_without_source_is_bus_as_before(monkeypatch, tmp_path):
    _profile(monkeypatch, tmp_path)                        # an old profile: no source / sources / chat_folders
    p = intake.cmd_profile()
    assert p["ok"] is True and p["source"] == "bus" and p["sources"] == [] and p["chat_folders"] == []
    assert p["shows"] == []


def test_profile_poll_sources_and_validation(monkeypatch, tmp_path):
    _profile(monkeypatch, tmp_path, "---\nname: X\nsource: poll  # сам\nsources: [chats, meetings, mail]\n"
                                    "chat_folders:\n  - Work\n  - \"Show #2\"\nshows: [DEMO]\n---\n")
    p = intake.cmd_profile()
    assert p["ok"] is True and p["source"] == "poll" and p["sources"] == ["chats", "meetings", "mail"]
    assert p["chat_folders"] == ["Work", "Show #2"] and p["shows"] == ["DEMO"]
    _profile(monkeypatch, tmp_path, "---\nname: X\nsource: pull\n---\n")
    assert "source" in intake.cmd_profile()["error"]
    _profile(monkeypatch, tmp_path, "---\nname: X\nsource: poll\nsources: [chats, fax]\n---\n")
    assert "fax" in intake.cmd_profile()["error"]
    _profile(monkeypatch, tmp_path, "---\nname: X\nsource: poll\n---\n")
    assert "sources" in intake.cmd_profile()["error"]       # poll with nothing to read is a misconfiguration
    _profile(monkeypatch, tmp_path, "---\nname: X\nsource: poll\nsources: [chats]\n---\n")
    assert "chat_folders" in intake.cmd_profile()["error"]  # chats without folders would read nothing (or everything)


def test_cursor_get_missing_then_set_and_get(tmp_path, monkeypatch):
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    assert intake.cursor_get("meetings") == {"ok": True, "source": "meetings", "value": None, "at": None}
    r = intake.cursor_set("meetings", "2026-12-12T10:00:00")
    assert r["ok"] is True and r["value"] == "2026-12-12T10:00:00" and r["previous"] is None
    g = intake.cursor_get("meetings")
    assert g["value"] == "2026-12-12T10:00:00" and g["at"]
    r2 = intake.cursor_set("meetings", "2026-12-12T10:00:00")      # idempotent: same value twice is fine
    assert r2["ok"] is True and r2["previous"] == "2026-12-12T10:00:00"
    assert intake.cursor_set("chats:Work", "77")["ok"] is True
    assert intake.cursor_get("meetings")["value"] == "2026-12-12T10:00:00"   # other sources untouched
    with pytest.raises(ValueError):
        intake.cursor_set("meetings", None)                                    # set needs a value; reset is separate
    assert intake.cursor_reset("meetings")["value"] is None
    assert intake.cursor_get("meetings")["value"] is None and intake.cursor_get("chats:Work")["value"] == "77"


def test_cursor_file_atomic_and_private(tmp_path, monkeypatch):
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    intake.cursor_set("mail", "uid-9")
    path = tmp_path / "cursors.json"
    assert json.loads(path.read_text())["mail"]["value"] == "uid-9"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cursors.json", "cursors.json.lock"]   # no temp leftovers


def test_cursor_corrupt_file_is_an_error_not_a_reset(tmp_path, monkeypatch):
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    (tmp_path / "cursors.json").write_text("{torn", encoding="utf-8")
    with pytest.raises(ValueError, match="cursors.json"):
        intake.cursor_get("mail")
    with pytest.raises(ValueError, match="cursors.json"):
        intake.cursor_set("mail", "x")
    assert (tmp_path / "cursors.json").read_text() == "{torn"   # never overwritten: a reset would re-read everything


def test_cursor_bad_names_and_values(tmp_path, monkeypatch):
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    for bad in ("", " ", "a\nb", "x" * 129):
        with pytest.raises(ValueError):
            intake.cursor_get(bad)
    with pytest.raises(ValueError):
        intake.cursor_set("mail", "x" * 1001)
    with pytest.raises(ValueError):
        intake.cursor_set("mail", 5)


def test_parallel_cursor_sets_lose_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    ts = [threading.Thread(target=intake.cursor_set, args=(f"chats:f{i}", str(i))) for i in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert {intake.cursor_get(f"chats:f{i}")["value"] for i in range(20)} == {str(i) for i in range(20)}


def test_cursor_cli(tmp_path):
    rc, r = run(["cursor", "get", "--source", "meetings"], log_dir=tmp_path)
    assert rc == 0 and r["value"] is None
    rc, r = run(["cursor", "set", "--source", "meetings", "--value", "abc"], log_dir=tmp_path)
    assert rc == 0 and r["ok"] is True and r["value"] == "abc"
    rc, r = run(["cursor", "get", "--source", "meetings"], log_dir=tmp_path)
    assert r["value"] == "abc"
    rc, r = run(["cursor", "set", "--source", "meetings"], log_dir=tmp_path)
    assert rc != 0                                                             # --value is required
    rc, r = run(["cursor", "set", "--source", "meetings", "--value", "b", "--expect", "zzz"], log_dir=tmp_path)
    assert rc == 2 and "expect" in r["errors"][0]
    rc, r = run(["cursor", "reset", "--source", "meetings"], log_dir=tmp_path)
    assert rc == 0 and r["value"] is None
    (tmp_path / "cursors.json").write_text("[]")
    rc, r = run(["cursor", "get", "--source", "meetings"], log_dir=tmp_path)
    assert rc == 2 and r["ok"] is False


def test_cursor_tools_in_mcp(monkeypatch, tmp_path):
    mod = _load_mcp_wrapper(monkeypatch)
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    assert mod.cursor_get("mail")["value"] is None
    assert mod.cursor_set("mail", "uid-1")["ok"] is True
    assert mod.cursor_get("mail")["value"] == "uid-1"
    assert mod.cursor_get("")["ok"] is False                 # errors are reported, the server never crashes
    (tmp_path / "cursors.json").write_text("{torn")
    assert mod.cursor_set("mail", "uid-2")["ok"] is False


def test_mail_finding_shape_from_poll_is_accepted(tmp_path):
    """intake-extract maps a mail to {kind: chat, ref: mail-<id>, at: <id>, label}, no lines, no url."""
    src = {"kind": "chat", "ref": "mail-<a1@b>", "at": "<a1@b>", "url": None, "label": "письмо «Плейты» от a@b, 12.12 10:00"}
    m = f(title="Прислать список плейтов", quote="пришли, пожалуйста, список плейтов до пятницы")
    m["source"] = src
    _, r = show(tmp_path, [m], label="почта 12.12")
    assert not r["errors"] and r["items"][0]["no"] == 1 and "письмо «Плейты»" in r["text"]
    _, r2 = show(tmp_path, [m], label="почта 12.12")
    assert r2["text"] == "[SILENT]" and r2["skipped"][0]["reason"] == "repeat"      # a re-read mail is not shown twice


def test_save_profile_validates_before_writing(monkeypatch, tmp_path):
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path / "home"))
    r = intake.save_profile("---\nrole: x\n---\n")
    assert r["ok"] is False and "no profile" in r["error"] and not (tmp_path / "home" / "profile.md").exists()
    good = "---\nname: Тестова Анна\nsource: poll\nsources: [meetings]\ntarget: memory\n---\n\n## Что для меня находка\nкомпоз\n"
    r = intake.save_profile(good)
    assert r["ok"] is True and r["name"] == "Тестова Анна" and r["source"] == "poll"
    path = tmp_path / "home" / "profile.md"
    assert path.read_text(encoding="utf-8") == good and oct(path.stat().st_mode & 0o777) == "0o600"
    r = intake.save_profile("---\nname: X\nsource: poll\n---\n")              # invalid: the good one stays
    assert r["ok"] is False and "sources" in r["error"] and path.read_text(encoding="utf-8") == good
    assert sorted(p.name for p in path.parent.iterdir() if not p.name.endswith(".lock")) == ["profile.md"]
    assert intake.save_profile(5)["ok"] is False


def test_save_profile_tool_in_mcp(monkeypatch, tmp_path):
    mod = _load_mcp_wrapper(monkeypatch)
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path))
    assert mod.save_profile("---\nname: X\n---\n")["ok"] is True and mod.profile()["name"] == "X"


# ---- fix round 1: save_profile hardening ----------------------------------------------------------------------------

BASE = "---\nname: Тестова Анна\nusernames: [anna_t]\naliases: [Анна]\nsource: poll\nsources: [meetings]\ntarget: memory\n---\n\nтело\n"


def test_save_profile_keeps_backups_and_reports_changed_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path))
    r = intake.save_profile(BASE)
    assert r["ok"] is True and r["created"] is True and not list(tmp_path.glob("profile.md.bak-*"))
    r = intake.save_profile(BASE.replace("тело", "новое тело").replace("sources: [meetings]", "sources: [meetings, mail]"))
    assert r["ok"] is True and r["created"] is False and r["changed"] == ["body", "sources"]
    baks = list(tmp_path.glob("profile.md.bak-*"))
    assert len(baks) == 1 and baks[0].read_text(encoding="utf-8") == BASE
    assert oct(baks[0].stat().st_mode & 0o777) == "0o600"
    for i in range(7):
        intake.save_profile(BASE.replace("тело", f"тело {i}"))
    assert len(list(tmp_path.glob("profile.md.bak-*"))) == 5                 # only the last 5 are kept


def test_save_profile_refuses_identity_changes_unless_writable(monkeypatch, tmp_path):
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path))
    monkeypatch.delenv("INTAKE_PROFILE_WRITABLE", raising=False)
    assert intake.save_profile(BASE)["ok"] is True                           # creating a new profile is allowed
    for a, b, key in (("name: Тестова Анна", "name: Другая", "name"), ("[anna_t]", "[other]", "usernames"),
                      ("aliases: [Анна]", "aliases: [Аня]", "aliases"), ("target: memory", "target: gate", "target"),
                      ("source: poll", "source: bus", "source"), ("target: memory", "target: memory\ngate_repos: [O/X-gate]", "gate_repos")):
        r = intake.save_profile(BASE.replace(a, b))
        assert r["ok"] is False and key in r["error"] and "INTAKE_PROFILE_WRITABLE" in r["error"], key
        assert (tmp_path / "profile.md").read_text(encoding="utf-8") == BASE
    monkeypatch.setenv("INTAKE_PROFILE_WRITABLE", "1")
    r = intake.save_profile(BASE.replace("name: Тестова Анна", "name: Другая"))
    assert r["ok"] is True and r["changed"] == ["name"]


def test_save_profile_over_unconfigured_file_is_a_creation(monkeypatch, tmp_path):
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path))
    monkeypatch.delenv("INTAKE_PROFILE_WRITABLE", raising=False)
    (tmp_path / "profile.md").write_text("---\nrole: x\n---\n", encoding="utf-8")
    assert intake.save_profile(BASE)["ok"] is True


# ---- fix round 1: seen-set (never lose late items) -------------------------------------------------------------------

def test_seen_filter_and_add(tmp_path, monkeypatch):
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    assert intake.seen_filter("mail", ["a", "b"]) == {"ok": True, "source": "mail", "ids": ["a", "b"]}
    assert intake.seen_add("mail", ["a"])["added"] == 1
    assert intake.seen_filter("mail", ["a", "b", "b"])["ids"] == ["b"]
    assert intake.seen_add("mail", ["a", "b"])["added"] == 1                 # idempotent
    assert intake.seen_filter("meetings", ["a"])["ids"] == ["a"]             # per source
    intake.cursor_set("mail", "2026-12-12T10:00:00")                       # cursor and seen live together
    assert intake.seen_filter("mail", ["a", "c"])["ids"] == ["c"]
    intake.cursor_reset("mail")
    assert intake.seen_filter("mail", ["a"])["ids"] == []                    # reset moves the bound, keeps seen
    assert intake.seen_filter("chats:W", [-100123, 7])["ids"] == ["-100123", "7"]   # ints become strings
    with pytest.raises(ValueError):
        intake.seen_add("mail", ["x" * 300])
    with pytest.raises(ValueError):
        intake.seen_add("mail", "abc")


def test_seen_cap_keeps_newest(tmp_path, monkeypatch):
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    intake.seen_add("chats:W", [str(i) for i in range(4990)])
    intake.seen_add("chats:W", [str(i) for i in range(4990, 5020)])
    assert intake.seen_filter("chats:W", ["0", "19", "20", "5019"])["ids"] == ["0", "19"]


def test_late_item_within_overlap_is_processed_seen_is_not(tmp_path, monkeypatch):
    """The poll loop as intake-poll runs it: read from cursor minus overlap, drop seen, process, seen_add, cursor_set."""
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    first = [("m1", "2026-12-12T09:00:00"), ("m2", "2026-12-12T10:00:00")]
    ids = intake.seen_filter("mail", [i for i, _ in first])["ids"]
    intake.seen_add("mail", ids)
    intake.cursor_set("mail", max(t for _, t in first))
    # a mail stamped 09:30 arrives late (after the 10:00 run); the next run reads since cursor - 24h
    since = intake.cursor_get("mail")["value"]
    window = [m for m in first + [("m3", "2026-12-12T09:30:00")] if m[1] >= "2026-12-11T10:00:00"]
    assert since == "2026-12-12T10:00:00"
    assert intake.seen_filter("mail", [i for i, _ in window])["ids"] == ["m3"]


def test_cursor_compare_and_set(tmp_path, monkeypatch):
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    assert intake.cursor_set("mail", "t1", expect="")["ok"] is True          # "" = expect never set
    with pytest.raises(ValueError, match="expect"):
        intake.cursor_set("mail", "t2", expect="t0")
    assert intake.cursor_get("mail")["value"] == "t1"
    assert intake.cursor_set("mail", "t2", expect="t1")["previous"] == "t1"


def test_seen_cli(tmp_path):
    rc, r = run(["seen", "add", "--source", "mail", "--ids", "a", "b"], log_dir=tmp_path)
    assert rc == 0 and r["added"] == 2
    rc, r = run(["seen", "filter", "--source", "mail", "--ids", "a", "c"], log_dir=tmp_path)
    assert rc == 0 and r["ids"] == ["c"]


def test_profile_poll_overlap_hours(monkeypatch, tmp_path):
    _profile(monkeypatch, tmp_path, "---\nname: X\n---\n")
    assert intake.cmd_profile()["poll_overlap_hours"] == 24
    _profile(monkeypatch, tmp_path, "---\nname: X\npoll_overlap_hours: 48\n---\n")
    assert intake.cmd_profile()["poll_overlap_hours"] == 48
    _profile(monkeypatch, tmp_path, "---\nname: X\npoll_overlap_hours: lots\n---\n")
    assert "poll_overlap_hours" in intake.cmd_profile()["error"]


# ---- fix round 1: data dirs, CLI errors, MCP tools for triage/journal ------------------------------------------------

def test_default_dirs_are_shared_and_legacy_kept(monkeypatch, tmp_path):
    monkeypatch.delenv("INTAKE_HOME", raising=False)
    monkeypatch.delenv("INTAKE_LOG_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(intake, "LEGACY_HOME", str(tmp_path / "none-home"))
    monkeypatch.setattr(intake, "LEGACY_LOG_DIR", str(tmp_path / "none-log"))
    assert intake.profile_path() == str(tmp_path / ".vfx-intake" / "profile.md")
    assert intake.cursors_path() == str(tmp_path / ".vfx-intake" / "log" / "cursors.json")
    assert os.path.dirname(intake.log_path("DEMO")) == str(tmp_path / ".vfx-intake" / "log")
    (tmp_path / "legacy-log").mkdir()
    (tmp_path / "legacy-home").mkdir()
    monkeypatch.setattr(intake, "LEGACY_HOME", str(tmp_path / "legacy-home"))
    monkeypatch.setattr(intake, "LEGACY_LOG_DIR", str(tmp_path / "legacy-log"))   # MAY4VFX Hermes layout exists
    assert intake.profile_path() == str(tmp_path / "legacy-home" / "profile.md")
    assert os.path.dirname(intake.log_path("DEMO")) == str(tmp_path / "legacy-log")
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path / "env"))
    assert os.path.dirname(intake.log_path("DEMO")) == str(tmp_path / "env")        # env always wins


def test_cli_oserror_is_json(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    rc, r = run(["cursor", "get", "--source", "mail"], log_dir=blocker / "sub")   # log dir under a file
    assert rc == 2 and r["ok"] is False and r["errors"]


def test_triage_tools_in_mcp(monkeypatch, tmp_path):
    mod = _load_mcp_wrapper(monkeypatch)
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    _, r = show(tmp_path, [f(), f(title="Опустить камеру в sh_0300", entities=["sh_0300"], lines=(30, 31))])
    a = r["items"][0]["id"]
    g = mod.get_finding("DEMO", "last", 1)
    assert g["ok"] is True and g["id"] == a
    assert mod.decide("DEMO", a, "taken", task=f"memory:{a}")["ok"] is True
    b = r["items"][1]["id"]
    assert mod.decide("DEMO", b, "snoozed", until="2026-10-16")["ok"] is True
    assert mod.decide("DEMO", b, "snoozed", until="пятница")["ok"] is False    # errors reported, no crash
    assert [x["id"] for x in mod.due("DEMO", "2026-10-16")["items"]] == [b]
    assert "text" in mod.due("DEMO", "2026-10-16", render=True)
    st = mod.stats("DEMO")
    assert st["ok"] is True and st["by_event"]["taken"] == 1
    assert mod.get_finding("DEMO", "99", 1)["ok"] is False


def test_gate_event_tool_in_mcp(monkeypatch, tmp_path):
    mod = _load_mcp_wrapper(monkeypatch)
    ev = mod.gate_event("gate.task.created", show="DEMO", issue="O/DEMO-gate#4", url="https://github.com/O/DEMO-gate/issues/4",
                        title="T", entities=["sh_1"], zone="CG")
    assert ev["ok"] is True and ev["type"] == "gate.task.created" and ev["data"]["entities"] == ["sh_1"]
    assert mod.gate_event("gate.task.taken", show="DEMO", issue="O/DEMO-gate#4", url="u", title="T")["ok"] is False


# ---- fix round 2 ----------------------------------------------------------------------------------------------------

def test_mcp_reads_live_journal_after_dry_run(monkeypatch, tmp_path):
    mod = _load_mcp_wrapper(monkeypatch)
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    live = mod.show_findings({"show": "DEMO", "rev": "r", "source_label": "L", "findings": [f()]})
    a = live["items"][0]["id"]
    assert mod.decide("DEMO", a, "snoozed", until="2026-10-16")["ok"] is True
    dry = mod.show_findings({"show": "DEMO", "rev": "r", "source_label": "L",
                             "findings": [f(title="Другое", lines=(70, 71), entities=["sh_0300"])]}, journal="x")
    assert dry["items"] and intake.JOURNAL == "x"                           # the dry run left the global set
    assert mod.get_finding("DEMO", "last", 1)["id"] == a                       # … but tools without journal read live
    assert [i["id"] for i in mod.due("DEMO", "2026-10-16")["items"]] == [a]
    assert mod.stats("DEMO")["by_event"] == {"shown": 1, "snoozed": 1}
    assert mod.get_finding("DEMO", "last", 1, journal="x")["title"] == "Другое"
    assert mod.stats("DEMO", journal="x")["by_event"] == {"shown": 1}


def test_seen_tools_accept_ints_in_mcp(monkeypatch, tmp_path):
    mod = _load_mcp_wrapper(monkeypatch)
    monkeypatch.setenv("INTAKE_LOG_DIR", str(tmp_path))
    assert mod.seen_add("chats:W", [1, "2"])["added"] == 2
    assert mod.seen_filter("chats:W", [1, 3])["ids"] == ["3"]
    import inspect
    assert "int" in str(inspect.signature(mod.seen_filter).parameters["ids"].annotation)


def test_due_default_date_is_today_in_intake_tz(monkeypatch):
    monkeypatch.setenv("INTAKE_TZ", "Pacific/Kiritimati")                  # UTC+14: often another day than UTC
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    assert intake.today() == _dt.now(ZoneInfo("Pacific/Kiritimati")).date().isoformat()
    monkeypatch.delenv("INTAKE_TZ")
    assert intake.today() == _dt.now(timezone_utc()).date().isoformat()


def timezone_utc():
    from datetime import timezone
    return timezone.utc


def test_save_profile_under_lock(monkeypatch, tmp_path):
    monkeypatch.setenv("INTAKE_HOME", str(tmp_path))
    monkeypatch.delenv("INTAKE_PROFILE_WRITABLE", raising=False)
    ts = [threading.Thread(target=intake.save_profile, args=(BASE.replace("тело", f"тело {i}"),)) for i in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert intake.cmd_profile()["ok"] is True
    assert len(list(tmp_path.glob("profile.md.bak-*"))) == 5 and not list(tmp_path.glob(".profile.md.*.tmp"))
