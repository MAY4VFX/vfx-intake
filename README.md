# vfx-intake — находки для любого агента

**Находка** — поручение конкретному человеку, которое затерялось во входящих: «перерендерь дым в 1040 к пятнице» в
рабочем чате, «пришли список плейтов» в письме, договорённость на созвоне. Агент (Hermes, Claude Code, Codex или
любой другой с MCP) читает входящие этого человека, отсекает шум, обсуждения и чужие задачи и показывает ему карточки
«📬 Находки». Человек отвечает «берём 1», «2 — дубль», «3 — не моё», «отложи 4 до пятницы» — и взятое становится
задачей (issue в gate-репо) или делом в памяти агента. Повторы, уже показанное и закрытое в источниках модуль помнит
сам: одно поручение человек видит один раз.

Модуль — это три части:

| часть | что делает |
|---|---|
| MCP-сервер `intake` (`vfx-intake-mcp`) | журнал находок, отсев повторов, карточки, профиль, курсоры чтения. Только stdlib + `mcp` |
| скиллы `skills/intake-*` | что считать находкой и как её показать, разбор ответов человека. Формат SKILL.md общий для Hermes, Claude Code, Codex |
| профиль человека `$INTAKE_HOME/profile.md` | чьи это находки, откуда читать, куда класть взятое, свои правила «что для меня находка» |

Скиллы общие, всё личное — только в профиле (он не лежит в репо).

## Режимы

Два независимых выбора в профиле: откуда берутся входящие (`source`) и куда уходит взятое (`target`).

| | `target: gate` | `target: memory` |
|---|---|---|
| **`source: bus`** | шина будит агента событиями (созвон расшифрован, пачка чата, комментарий трекера); «берём» → issue в `<owner>/<SHOW>-gate` | события шины; «берём» → дело в памяти агента |
| **`source: poll`** | агент сам по расписанию читает свои подключения (чаты, созвоны, почта); «берём» → issue в gate | без шины и без gate — самый простой вариант для одного человека |

- `bus` — нужен MCP `bus` (платформа MAY4VFX, ниже). Профиль без поля `source` — это `bus`, как было до режимов.
- `poll` — скилл `intake-poll` по расписанию агента: для каждого источника берёт курсор (`cursor_get`) и читает
  инструментами самого агента (`agent-memory` для Telegram-папок, `slate` для созвонов, почтовый инструмент) с
  перекрытием — от курсора минус `poll_overlap_hours` (24 ч), чтобы дошло опоздавшее; уже разобранное отсекает
  `seen_filter`. Пачки уходят в `intake-extract`; `seen_add` и `cursor_set` — только после того, как пачка показана.
  Упал разбор — ничего не двигается и не теряется; разобранное второй раз не разбирается.
- `gate` — у агента есть доступ к gate-репо шоу через `gh`; `memory` — нет gate, дело живёт в памяти агента и в
  журнале (`task: memory:<id>`).

## Скиллы

| скилл | когда |
|---|---|
| `intake-onboard` | первый запуск: расспрашивает человека, выбирает режимы по тому, что у агента есть, пишет профиль, делает пробный прогон и (для poll) ставит расписание |
| `intake-extract` | разбор: звонок шины (`events[]`) или пачка из poll → находки → карточки «📬 Находки» |
| `intake-poll` | режим poll: по расписанию читает новое по курсорам и отдаёт в `intake-extract` |
| `intake-triage` | ответ человека на карточки: берём / дубль / не моё / отложи, «покажи актуальное» |
| `intake-sync` | события `gate.task.*` из шины → журнал (только `bus` + `gate`) |
| `intake-journal` | качество извлечения по журналу: доля взятых, причины отказов |

## Установка

Нужны Python ≥ 3.10 и [uv](https://docs.astral.sh/uv/) (`uvx` на PATH). После установки — в разговоре с агентом:
«запусти intake-onboard».

Каталог данных по умолчанию — `~/.vfx-intake` (профиль) и `~/.vfx-intake/log` (журнал, курсоры), одинаково для CLI
и MCP-сервера; env `INTAKE_HOME` / `INTAKE_LOG_DIR` его меняют.

### Claude Code

```
/plugin marketplace add MAY4VFX/vfx-intake
/plugin install vfx-intake@vfx-intake
```

Плагин приносит скиллы и MCP-сервер `intake` (`.mcp.json`:
`uvx --from git+https://github.com/MAY4VFX/vfx-intake@v0.1.0 vfx-intake-mcp`, `INTAKE_HOME=~/.vfx-intake`,
`INTAKE_LOG_DIR=~/.vfx-intake/log`). Все скиллы работают через MCP — терминал и `INTAKE_BIN` не нужны.

**Обновление.** Сервер закреплён на теге релиза (`@v0.1.0`), скиллы — на версии плагина. Новая версия:
`/plugin marketplace update vfx-intake`, затем `/plugin update vfx-intake` (новый `.mcp.json` приносит новый тег).
В своих конфигах Codex/Hermes/других агентов меняй тег в `git+…@vX.Y.Z` сам.

### Codex

`~/.codex/config.toml`:

```toml
[mcp_servers.intake]
command = "uvx"
args = ["--from", "git+https://github.com/MAY4VFX/vfx-intake@v0.1.0", "vfx-intake-mcp"]
env = { INTAKE_HOME = "/Users/<you>/.vfx-intake", INTAKE_LOG_DIR = "/Users/<you>/.vfx-intake/log" }
```

Скиллы — скопируй `skills/*` из клона (`git clone https://github.com/MAY4VFX/vfx-intake`) в каталог скиллов Codex
(`~/.codex/skills/`).

### Hermes

```yaml
mcp_servers:
  intake:
    command: python3                         # или uvx --from git+https://github.com/MAY4VFX/vfx-intake@v0.1.0 vfx-intake-mcp
    args: [/opt/data/ext/vfx-intake/bin/intake_mcp.py]
    env: { INTAKE_HOME: /opt/data/intake, INTAKE_LOG_DIR: /opt/data/extract-log }
skills:
  external_dirs:
    - /opt/data/ext/vfx-intake/skills
```

`INTAKE_BIN=/opt/data/ext/vfx-intake/bin/intake.py` — для терминальных команд разбора звонков шины (`spill`, `when`).
Запуск по пути (`bin/intake.py`, `bin/intake_mcp.py`) работает
из клона без установки пакета; MCP-серверу нужен пакет `mcp` в том Python, которым он запущен. Для `poll` расписание
ставит сам агент (cron Hermes) — это делает `intake-onboard`.

### Любой другой агент с MCP

MCP-сервер по stdio: `uvx --from git+https://github.com/MAY4VFX/vfx-intake@v0.1.0 vfx-intake-mcp` (или
`pip install git+https://github.com/MAY4VFX/vfx-intake` → `vfx-intake-mcp`), имя сервера у агента — **`intake`**
(скиллы зовут `mcp__intake__*`). Скиллы — `skills/*/SKILL.md`: подключи как умеет агент (каталог скиллов,
системные инструкции). Окружение — ниже.

## Профиль

`$INTAKE_HOME/profile.md` — frontmatter + свободный текст. Обычно его пишет `intake-onboard`; шаблон —
`profile.example.md`. Frontmatter — простой YAML: `key: value`, `key: [a, b]` или блочный список `- a`; ` #` —
комментарий.

| ключ | что это |
|---|---|
| `name` | человек как в трекерах — `assignee` находок. Без него intake не настроен |
| `aliases` | как зовут в речи и чатах; первое слово первого латинского алиаса — фильтр отправителя в Telegram |
| `usernames` | ники в Telegram без `@` — по ним узнаются его собственные сообщения |
| `role` | роль на проектах |
| `source` | `bus` (по умолчанию) или `poll` |
| `sources` | для `poll`: что читать — подмножество `chats`, `meetings`, `mail` (непустое) |
| `chat_folders` | для `poll` + `chats`: папки `agent-memory` (scope `folder:<имя>`), из которых читать чаты |
| `shows` | коды шоу (имя журнала находок); без шины — первый код идёт по умолчанию, иначе `INBOX` |
| `target` | `gate` (по умолчанию) или `memory` |
| `gate_repos` | `owner/<SHOW>-gate`: куда заводить задачи без шины и куда можно писать комментарии (для `gate`) |
| `poll_overlap_hours` | для `poll`: на сколько часов до курсора перечитывать (по умолчанию 24) |

`name`, `aliases`, `usernames`, `gate_repos`, `target`, `source` готового профиля `save_profile` не меняет без env
`INTAKE_PROFILE_WRITABLE=1`; каждая перезапись оставляет `profile.md.bak-<время>` (пять последних).

Тело — правила самого человека: «Что для меня находка», «Что игнорировать», «Примеры». Они могут только **сужать**
общие ворота `intake-extract`, но не ослаблять их.

Не настроен (нет файла или `name`): `profile()` → `{ok: false, error: "intake not configured: no profile"}`; скиллы
тогда молчат по расписанию и отвечают человеку «⚠️ intake не настроен — запусти intake-onboard». Владельца по
умолчанию нет.

## Окружение

| переменная | что это |
|---|---|
| `INTAKE_HOME` | каталог `profile.md` (по умолчанию `~/.vfx-intake`; если на машине есть `/opt/data/intake` или `/opt/data/extract-log` — раскладка Hermes MAY4VFX — то `/opt/data/intake`) |
| `INTAKE_LOG_DIR` | журнал `<SHOW>.jsonl` и курсоры `cursors.json` (по умолчанию `~/.vfx-intake/log`; раскладка Hermes — `/opt/data/extract-log`) |
| `INTAKE_PROFILE_WRITABLE` | `1` — `save_profile` может менять имя, ники, алиасы, `gate_repos`, `target`, `source` готового профиля |
| `INTAKE_BIN` | путь к `bin/intake.py` — только для терминального запасного пути и разбора звонков шины в Hermes |
| `INTAKE_OWNER` | запасное имя владельца для `intake.py`, если в профиле нет `name` |
| `INTAKE_GATE_REPOS` | запасной список репо для `comment_issue`, через запятую; складывается с `gate_repos` |
| `INTAKE_TZ` | часовой пояс подписей и дат (по умолчанию `UTC`) |
| `CONFIG_REV` | версия конфига и скиллов; пишется в каждую находку (`rev`) для сравнения версий |

## MCP-инструменты `intake`

| группа | инструменты |
|---|---|
| профиль | `profile`, `save_profile` (только `intake-onboard`) |
| разбор | `open_matters`, `show_findings`, `gate_events`, `comment_issue` |
| решения | `get_finding`, `decide`, `due`, `gate_event`, `stats` |
| poll | `cursor_get`, `cursor_set` (с `expect` — compare-and-set), `cursor_reset`, `seen_filter`, `seen_add` |

Курсор — нижняя граница чтения источника (`chats:<папка>`, `meetings`, `mail`); рядом — `seen`, до 5000 последних
разобранных id. Всё в `$INTAKE_LOG_DIR/cursors.json` атомарно (временный файл + rename, права 0600). Битый файл —
ошибка, не тихий сброс.

## CLI (`vfx-intake` или `python3 bin/intake.py`)

```bash
# показать находки: stdin {show, rev, source_label, zones?, findings[]}
python3 "$INTAKE_BIN" show --file findings.json
# → {ok, batch, text, items[{no,id,title,similar_to}], skipped[{id,title,reason,match}], errors[{index,errors}]}
#   text = "[SILENT]", если нового нет

python3 "$INTAKE_BIN" get --show DEMO --batch 17 --no 2          # находка по номеру пачки и строки (--batch last)
python3 "$INTAKE_BIN" profile                                   # профиль → {ok, name, …, source, sources, …} | {ok: false}
python3 "$INTAKE_BIN" cursor get --source meetings              # курсор poll → {ok, source, value, at}
python3 "$INTAKE_BIN" cursor set --source meetings --value 2026-12-12T10:00:00 [--expect <старое>]
python3 "$INTAKE_BIN" cursor reset --source meetings
python3 "$INTAKE_BIN" seen filter --source mail --ids <id1> <id2>    # → {ids: ещё не разобранные}
python3 "$INTAKE_BIN" seen add --source mail --ids <id1> <id2>

# решение человека: taken | merged | declined | snoozed
python3 "$INTAKE_BIN" decide --show DEMO --id <id> --event taken --task OWNER/DEMO-gate#41 --comment "через кэш"
python3 "$INTAKE_BIN" decide --show DEMO --id <id> --event taken --task memory:<id>   # target: memory
python3 "$INTAKE_BIN" decide --show DEMO --id <id> --event declined --reason "не моё"
python3 "$INTAKE_BIN" decide --show DEMO --id <id> --event snoozed --until 2026-10-16

python3 "$INTAKE_BIN" due --show DEMO [--date 2026-10-16]         # отложенное, срок которого наступил
python3 "$INTAKE_BIN" gate-event --type gate.task.created --show DEMO --issue OWNER/DEMO-gate#41 \
  --url https://github.com/OWNER/DEMO-gate/issues/41 --title "sh_1040 — дым без строба"
python3 "$INTAKE_BIN" gate-sync --show DEMO --file events.json [--journal dry13]
python3 "$INTAKE_BIN" stats --show DEMO [--since 2026-10-01]
```

## Приватность

- Модуль ничего не отправляет наружу сам: MCP-сервер и CLI пишут только в локальные `INTAKE_HOME`/`INTAKE_LOG_DIR`.
  Источники читает агент своими подключениями; в шину находки уходят, только если агент подключён к шине (`bus`).
- В журнале лежат цитаты из чатов, писем и созвонов — это личные данные. Держи `INTAKE_LOG_DIR` на диске агента,
  не в git и не в общих папках.
- Профиль — данные человека; в репо его не коммить. Улучшения скиллов — issue/PR в этот репо, без цитат из
  чужих переписок.

## Платформа MAY4VFX

На платформе MAY4VFX intake работает в режиме `bus`: шина задач (`https://bus.ai-vfx.com`, MCP `bus`) будит агента
событиями `meetings.transcript.ready`, `chats.batch.ready`, `cerebro.task.*`; агент публикует `intake.finding.*`,
«берём» — `gate.task.taken` / `gate.task.created`, а события `gate.task.*` возвращаются маршрутом `journal`
(`intake-sync`). Подключение агента к шине и модулям — инструкция `/connect` шины.

## Разработка

```bash
uv run --with pytest --with . python -m pytest -q    # или python3 -m pytest -q из корня при установленном mcp
```

Код — `vfx_intake/` (`intake.py` — ядро, только stdlib; `intake_mcp.py` — MCP-сервер). `bin/intake.py` и
`bin/intake_mcp.py` — тонкие шимы для запуска по пути. Контрактные тесты событий берут схемы шины из `BUS_SCHEMAS`
или соседнего `../bus_mcp/schemas`, иначе пропускаются.
