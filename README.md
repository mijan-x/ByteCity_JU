# ByteCity_JU — Night Watch

**RUET CSE Fest 2K27 · Byte City AI Hackathon · Mission 01 (online preliminary)**

A real-time fraud rule engine for a fictional bank. It is one HTTPS service that reads a stream of account events and answers each one with a decision: approve, hold, or decline.

**Live service:** https://ruel-preli-hackathon-ju-segfault.baksho.app

| Endpoint | Purpose |
|---|---|
| `GET /health` | Returns `{"status":"ok"}` |
| `POST /decide` | One event in, one decision out |

## Judge quickstart

This is an API-only submission. The grader needs the base URL and repository; no frontend is required.

| Submission item | Value |
|---|---|
| Base URL | `https://ruel-preli-hackathon-ju-segfault.baksho.app` |
| Repository | `https://github.com/mijan-x/ByteCity_JU` |
| Health check | `GET /health` |
| Decision route | `POST /decide` |

```bash
curl -fsS https://ruel-preli-hackathon-ju-segfault.baksho.app/health
# {"status":"ok"}
```

## What is implemented

- Per-`session_id` isolation for concurrent simulated nights.
- Strict `seq` ordering with configurable gap timeout.
- Duplicate replay, payload mismatch, stale-sequence handling, and invalid-event semantics.
- Exact balances, holds, freezes, analyst verdicts, and INTERNAL-transfer settlement.
- Natural-language rules compiled against the published keyword table.
- Strict rule types, nested `all` / `any` / `not`, priorities, disabled rules, and stop flags.
- All published built-in facts and `f.*` features, including inclusive time windows and missing-value behavior.
- Deterministic offline fixtures plus concurrency and compiler tests.

## Why the problem is difficult

Events for a "night" (a session) arrive over the network the way real traffic does: out of order, duplicated, late, or never. Rules are written in plain English and can be replaced mid-night. Every response must reflect an exact ledger of balances, holds and freezes. So the service has to do three hard things at once: **sequence** messy delivery, **compile** English into precise rules, and **keep money correct**.

## Architecture

```
POST /decide
   │
   ├─ main.py        parse JSON → validate → find session   (400 errors)
   │
   ├─ session.py     per-session queue, strict seq order, gap timer,
   │                 duplicates / mismatch / stale handling
   │
   ├─ compiler.py    RULES_UPDATE: English text → JSON rules (Claude), validated
   │
   ├─ engine.py      evaluate rules over facts (strict types, priority order)
   │      └─ features.py   built-in facts and every f.* feature
   │
   └─ session.py     ledger: balances, holds, freezes, analyst verdicts
```

| Part | File | Responsibility |
|---|---|---|
| API | `app/main.py` | Routes requests, enforces the 8 s per-request budget |
| Validation | `app/validation.py` | Event shape and enum checks; `400` error codes |
| Sequencer + ledger | `app/session.py` | Ordering, gap timeout, idempotency, balances, holds, freezes |
| Rule compiler | `app/compiler.py` | English rule text → exact JSON rule via the Anthropic API |
| Rule engine | `app/engine.py` | Operators, `all` / `any` / `not`, priority order, `stop` |
| Facts and features | `app/features.py`, `app/keywords.py` | Windowed counts, sums and lookups behind the `f.*` keywords |
| Time helpers | `app/timeutil.py` | Timestamp parsing and Dhaka-clock hour buckets |

## Design decisions

**Strict ordering with a gap timer.** Each session has its own queue and a drain task that processes events strictly by `seq`. If a slot is missing, the service waits up to the session's `gap_timeout_ms`, then gives up on that slot and moves on. A late copy of an abandoned slot gets `409 STALE_SEQ`.

**Idempotency.** A duplicate (same `seq`, same payload) returns exactly the first response. The same `seq` with a different payload returns `409 PAYLOAD_MISMATCH`. Invalid events (`400`) do not consume a sequence turn.

**A validated AI rule compiler.** Each English rule is compiled by Claude, then checked before it is accepted:
- the JSON structure must be valid;
- every fact name must exist in the keyword table (unknown concepts become `undefined.*`, which reads as a missing fact);
- every number in the JSON must appear in the source sentence.

A failed check is retried once; a second failure returns `422 COMPILATION_FAILED`. Rules compile in parallel and are cached by text, so a repeated sentence costs nothing. Temperature is 0, and prompt caching is used where the provider supports it.

**Strict rule semantics.** Booleans are never numbers. A missing fact makes every comparison false except `is_missing`. Rules run in `(priority, id)` order; disabled rules are skipped; `stop` ends evaluation.

**Money pipeline.** For every money event, in order:
1. Money-in is credited and approved.
2. A frozen account is declined (`ACCOUNT_FROZEN`).
3. Insufficient available balance is declined (`INSUFFICIENT_FUNDS`).
4. The rule engine runs.
5. A hold beyond the hour's capacity becomes an approval with `HOLD_CAPACITY_EXCEEDED`.
6. A decline from a rule with `freeze` freezes the account.
7. The ledger is updated: approvals debit, holds reserve, declines change nothing. Analyst verdicts release or capture holds, and internal transfers credit the receiver.

**Isolation and concurrency.** All state is in memory and keyed by `session_id`. Sessions never share data, so many nights can run at once. Run a **single** process (`--workers 1`), since sessions live in that process's memory.

**Rule precedence.** Rules are sorted by `(priority, id)`. Every matching rule is reported in evaluation order; the current decision and reason are replaced by each later match until a matching `stop` rule ends evaluation.

## Challenge requirements mapped to code

| Requirement | Implementation |
|---|---|
| `GET /health`, `POST /decide` | `app/main.py` |
| Request and event validation | `app/validation.py` |
| Out-of-order and missing delivery | `app/session.py` gap timer and sequencer |
| Idempotency and stale events | `app/session.py` response cache and sequence state |
| English rule interpretation | `app/compiler.py` plus `app/keywords.py` |
| Rule evaluation and facts | `app/engine.py`, `app/features.py` |
| Ledger and bank mechanics | `app/session.py` |
| Production container | `Dockerfile` |

## Run locally

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then add your ANTHROPIC_API_KEY (the file is git-ignored)
uvicorn app.main:app --port 8000 --workers 1
```

Configuration (environment variables): `LLM_PROVIDER` (default `anthropic`), `LLM_MODEL` (default `claude-haiku-5-5`), `ANTHROPIC_API_KEY`, `COMPILE_TIMEOUT_S`. Secrets live only in `.env` and the host's settings, never in the repository.

## Tests

```bash
# Offline: a mock compiler is fed the official compiled example
COMPILER_MOCK_FILE=tests/all_mock.json uvicorn app.main:app --port 8000 &
python tests/replay_night.py docs/Night_Watch_Night_0.json   # full night, incl. out-of-order delivery
python tests/test_mechanics.py                               # 25 checks: validation, idempotency, holds, freezes, gaps
python tests/test_features.py                                # 45 checks: every f.* feature (no server needed)
python tests/load_nights.py docs/Night_Watch_Night_0.json 25 # 25 concurrent nights

# Online: real AI compiler (needs ANTHROPIC_API_KEY)
python tests/test_compiler.py
python tests/test_compiler.py tests/compiler_cases.json      # 15 extra wordings
```

## Deploy

Any Docker host works (`Dockerfile` included, listens on `$PORT`). Set these variables in the host's secret/environment settings:

```text
LLM_PROVIDER=anthropic
LLM_MODEL=claude-haiku-5-5
ANTHROPIC_API_KEY=<secret>
COMPILE_TIMEOUT_S=6.0
```

Run one replica with one worker. The host must not sleep or restart during evaluation, because night state is intentionally held in memory.

The container starts with:

```text
uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1
```

## Repository layout

```text
app/       Service implementation
docs/      Problem statement, rule language, and Night 0 companion file
tests/     Replay, feature, mechanics, compiler, and load tests
Dockerfile Container build and production start command
```

## Tech stack

Python 3.12 · FastAPI · uvicorn · httpx · Anthropic Messages API (Claude) for rule compilation.

## AI assistants used

- **Claude (Anthropic)**: used as a coding assistant to help design and write this service and its tests.
- **Claude at runtime**: the deployed service calls Claude through the Anthropic API (model set by `LLM_MODEL`, default `claude-haiku-5-5`) to translate English rule text into the rule language.
