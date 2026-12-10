"""Night Watch API: GET /health, POST /decide."""
import asyncio
import json
import logging
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .session import SESSIONS, Session, fingerprint, REQUEST_BUDGET_S
from .validation import validate_event, MONEY

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("nightwatch")

app = FastAPI(title="Night Watch")


def _err(status, code):
    return JSONResponse(status_code=status, content={"error": code})


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    started = time.monotonic()
    deadline = started + REQUEST_BUDGET_S
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return _err(400, "MALFORMED_JSON")
    if not isinstance(ev, dict):
        return _err(400, "MALFORMED_JSON")

    code = validate_event(ev)
    if code:
        return _err(400, code)

    sid, t = ev["session_id"], ev["type"]
    sess = SESSIONS.get(sid)
    if sess is None:
        if t != "SESSION_START":
            return _err(400, "UNKNOWN_SESSION")
        sess = Session(sid, ev["config"])
        SESSIONS[sid] = sess

    if t in MONEY:
        if ev["account_id"] not in sess.accounts:
            return _err(400, "UNKNOWN_ACCOUNT")
        if (t == "TRANSFER" and ev["rail"] == "INTERNAL"
                and ev["counterparty"]["account_id"] not in sess.accounts):
            return _err(400, "UNKNOWN_ACCOUNT")

    kind, val = sess.enqueue(ev, fingerprint(ev), deadline)
    if kind == "error":
        return _err(*val)
    if kind == "cached":
        status, body = val
        return JSONResponse(status_code=status, content=body)

    fut = val
    try:
        status, body = await asyncio.wait_for(asyncio.shield(fut), timeout=max(0.05, deadline - time.monotonic() - 0.4))
    except asyncio.TimeoutError:
        # Out of time: stop waiting for missing earlier events and answer now.
        sess.force_until(ev["seq"])
        try:
            status, body = await asyncio.wait_for(asyncio.shield(fut), timeout=max(0.05, deadline + 0.4 - time.monotonic()))
        except asyncio.TimeoutError:
            log.error("timeout on %s seq %s", sid, ev["seq"])
            return JSONResponse(status_code=200, content={"decision": "ACK", "reason_codes": ["NONE"],
                                                          "matched_rules": [], "actions": []})
    return JSONResponse(status_code=status, content=body)
