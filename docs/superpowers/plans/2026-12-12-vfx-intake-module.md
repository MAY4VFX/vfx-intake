# vfx-intake как модуль — план

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** находки — самостоятельный модуль для любого агента (с шиной или без, с gate или без).
**Spec:** `docs/superpowers/specs/2026-12-12-vfx-intake-module-design.md`.

## Global Constraints
- Обратная совместимость: тенанты платформы MAY4VFX с `source: bus` и `target: gate|memory` работают без изменений поведения.
- `intake.py` — только stdlib; MCP-сервер — stdlib + `mcp`.
- Имя MCP-сервера у агента — `intake`; инструменты не переименовываются.
- В репо нет личных данных (профили людей, ники, внутренние секреты) — до публикации.

## Review Focus
1. `poll`: курсор не двигается, если разбор упал (ничего не теряется) и не читает одно и то же дважды.
2. Профиль без `source` — считается `bus` (как раньше).
3. `uvx …vfx-intake-mcp` на чистой машине стартует и отвечает на `profile()`.
4. Плагин Claude Code ставится из репо и видит скиллы и сервер.

### Task 1: Упаковка
`pyproject.toml` (пакет `vfx_intake`, entry points `vfx-intake` → CLI intake.py, `vfx-intake-mcp` → MCP stdio;
зависимость `mcp`), `bin/` остаётся рабочими скриптами (совместимость путей). Тест: `uv run vfx-intake profile`,
запуск MCP по stdio и вызов `profile()` из теста.

### Task 2: Режим `poll`
`intake.py`: `cursor get|set --source <name>` (+ MCP `cursor_get`, `cursor_set`), хранение в `$INTAKE_LOG_DIR/cursors.json`
атомарно; профиль: `source`, `sources`. Скилл `skills/intake-poll/SKILL.md`. `intake-extract`: вход «пачка из poll».
Тесты курсоров (идемпотентность, атомарность, нет профиля → bus).

### Task 3: Плагин и README
`.claude-plugin/plugin.json`, `.mcp.json` (`intake` через `uvx`), `.claude-plugin/marketplace.json`; README:
что это, установка для Hermes / Claude Code / Codex / любого MCP-агента, профиль, режимы. Убрать `profiles/roman.example.md`.

### Task 4: `intake-onboard`
Скилл онбординга по спеке; ссылки на него из README и `/connect` шины.

### Task 5: Переезд MAY4VFX
bus_mcp: `intake/` → удалить, README → ссылка на vfx-intake; `config/connect.md` → установка vfx-intake.
ai_influencer: `INTAKE_REPO=MAY4VFX/vfx-intake`, пути `/opt/data/ext/vfx-intake/...` (args MCP, external_dirs,
INTAKE_BIN) для тенантов платформы; токен чтения — добавить репо vfx-intake (или публичность).

### Task 6: Публикация (с «да» владельца)
Проверка содержимого и истории на личные/внутренние данные → отчёт владельцу → `gh repo edit --visibility public`.
