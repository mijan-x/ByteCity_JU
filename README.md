# Night Watch — RUET CSE Fest 2K27 · Byte City · Mission 01

Real-time fraud rule engine for Byte City Bank. One HTTP service:

- `GET /health` → `{"status":"ok"}`
- `POST /decide` → one event in, one decision out

## How it works

| Part | File | What it does |
|---|---|---|
| API | `app/main.py` | Parses JSON, validates, routes to the night's session, enforces the 8 s budget |
| Validation | `app/validation.py` | 400 errors: `MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE` (+ `UNKNOWN_SESSION` / `UNKNOWN_ACCOUNT` in `main.py`) |
| Sequencer + ledger | `app/session.py` | Per-session ordering by `seq`, gap timeout (`gap_timeout_ms`), duplicates (same answer), `PAYLOAD_MISMATCH`, `STALE_SEQ`; balances, holds, hold capacity per Dhaka hour, analyst verdicts, freezes, INTERNAL transfers |
| Rule compiler | `app/compiler.py` | English rule text → exact JSON rule using an AI API (Anthropic or OpenAI). Each rule compiled in parallel, temperature 0, output checked against the keyword table and the numbers in the text, retried once, cached by text. Failure → `422 COMPILATION_FAILED` |
| Rule engine | `app/engine.py` | Strict-typed operators, `all`/`any`/`not`, priority + id order, stop flag |
| Facts & features | `app/features.py` | Built-in facts and every `f.*` feature in the keyword table |

All state is in memory, isolated per `session_id`. Run **one** process (`--workers 1`).

## Run locally

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export LLM_PROVIDER=anthropic ANTHROPIC_API_KEY=...   # or LLM_PROVIDER=openai OPENAI_API_KEY=... LLM_MODEL=...
uvicorn app.main:app --port 8000
```

## Tests

```bash
# Offline (mock compiler fed with the official worked example from the Rule Language doc)
COMPILER_MOCK_FILE=tests/all_mock.json uvicorn app.main:app --port 8000 &
python tests/replay_night.py docs/Night_Watch_Night_0.json
python tests/test_mechanics.py
```

## Deploy

Any Docker host works (Railway recommended: no sleeping). Set the env vars from `.env.example` in the host's settings, never in the repo.

## Tech stack

Python 3.12 · FastAPI · uvicorn · httpx · Anthropic / OpenAI API for rule compilation.

## AI assistants used

- **Claude (Anthropic)** — used as a coding assistant to help write this service and its tests.
- **AI API at runtime** — the service calls an LLM (Anthropic Claude or OpenAI, chosen by `LLM_PROVIDER`) to translate the English rule texts into the rule language.

Every team member has reviewed the code and can explain it.
