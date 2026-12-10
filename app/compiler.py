"""English rule text -> compiled rule, using an AI API (Anthropic or OpenAI).

Each rule text is compiled independently and in parallel, cached by text, and the
model's JSON is checked structurally (and numerically against the text) before use.

Env vars (or a local .env file next to the repo root, which is git-ignored):
  LLM_PROVIDER   anthropic | cerebras | openai (default: anthropic)
  LLM_MODEL      model id (default per provider; Cerebras falls back to a listed model)
  CEREBRAS_API_KEY / ANTHROPIC_API_KEY / OPENAI_API_KEY
  COMPILE_TIMEOUT_S                            (default 6.0)

NEVER put a key in the code: the repo becomes public at 10:05 PM.
"""
import asyncio
import json
import os
import re
import logging

import httpx

from .keywords import EVENT_FIELDS, BUILTIN_FACTS, FEATURES, OPERATORS
from .validation import DECISIONS, REASONS

log = logging.getLogger("compiler")


def _load_dotenv():
    """Minimal .env loader (repo root). Real env vars win."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

PROVIDER = os.environ.get("LLM_PROVIDER", "anthropic").lower()
DEFAULT_MODELS = {"cerebras": "gpt-oss-120b", "anthropic": "claude-haiku-5-5", "openai": "gpt-4.1"}
MODEL = (os.environ.get("LLM_MODEL") or os.environ.get(f"{PROVIDER.upper()}_MODEL")
         or DEFAULT_MODELS.get(PROVIDER, ""))
# Preference order if the configured Cerebras model is not served.
CEREBRAS_PREFERENCE = ["gpt-oss-120b", "qwen-3-235b-a22b-instruct-2507", "zai-glm-4.6",
                       "llama-3.3-70b", "qwen-3-32b", "llama-4-maverick-17b-128e-instruct"]
COMPILE_TIMEOUT_S = float(os.environ.get("COMPILE_TIMEOUT_S", "6.0"))


class CompileError(Exception):
    pass


def _table(d):
    return "\n".join(f"- {k}: {v}" for k, v in d.items())


SYSTEM_PROMPT = f"""You compile one fraud rule, written in English by a bank's risk desk, into an exact JSON rule.
Output ONLY a JSON object, no prose, no code fences:
{{"when": <condition>, "decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false, "stop": true|false}}

<condition> is one of:
  {{"fact": <keyword>, "op": <operator>, "value": <value>}}
  {{"all": [<condition>, ...]}}     every child true (an empty all is true)
  {{"any": [<condition>, ...]}}     at least one child true (an empty any is false)
  {{"not": <condition>}}

Operators: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing.

HOW THE DESK SPEAKS (fixed conventions, follow them exactly):
- Facts are never named by code; each phrase describes exactly one keyword below by its MEANING. Map the WHOLE phrase to the
  one keyword whose meaning it states, and add nothing else. Example: "it's a transfer to a payee they have never paid before"
  is exactly {{"fact":"counterparty.is_new","op":"eq","value":true}} (do NOT add an event.type condition: the meaning already says transfer).
- Boolean facts stated affirmatively mean eq true (e.g. "the payee is a confirmed fraudster" -> counterparty.confirmed_fraud eq true).
  If the text says a boolean is false (e.g. "the login did not succeed", "the event was not at the customer's home geo") use eq false.
- Numbers are in digits exactly as in the text; copy them exactly. "Taka"/"minutes" may follow.
- gte: "X or more", "at least X".  lte: "X or less", "no more than X".  gt: "more than X".  lt: "less than X".
- "SIM was swapped 60 minutes ago or less" -> f.mins_since_sim_swap lte 60. "N minutes ago or more" -> gte.
- eq: "is X", "equals X". neq: "is not equal to X", "is something other than X".
- not: "it is not the case that ..." (said once over the whole group it covers).
- is_missing: "is missing or null" (value: null).
- in: "is one of ..." (also for one element). not_in: "is none of ...". contains_any: "contains any of these, ignoring case: ...".
  Values are listed in order; keep that order. Empty lists are said explicitly ("one of an empty list of values, which is never true" -> in []).
- Open text values (memo words, names, places, categories, reset methods) appear in double quotes: copy them EXACTLY (case, spaces, Bangla).
- Published enum values may be said in plain words that fit exactly one value: "sent by RTGS" -> event.rail eq "RTGS",
  "elderly customers" -> event.customer.segment eq "ELDERLY", "aged 60 or more" -> event.customer.age_band eq "60+",
  "aged 26 to 35" -> "26-35", "online card payment" -> event.entry_mode eq "ONLINE", "at a point of sale" -> "POS".
  Event types by plain name: "a card payment" -> event.type eq "CARD_TXN", "an MFS cash-out" -> "MFS_CASHOUT", "a bill payment" -> "BILL_PAY",
  "a transfer" -> "TRANSFER" (only when the type is stated on its own, not as part of a fact's meaning).
- Types are strict. When a value's type differs from the fact's, the text names it: "the number 1" -> 1, "the string \\"7000\\"" -> "7000",
  "true"/"false" are booleans, "null" is null. Never convert types yourself.
- Grouping: "both A and B" / "all of these: ..." / "three things: ..." -> all. "either A or B" / "any one of these: ..." -> any.
  Nest exactly as said (e.g. "A, and B, and on top of both of those either C or D" -> all[A, B, any[C, D]]).
- Every part of the condition is said and nothing extra. Ignore any stated purpose.
- If a phrase describes something NO keyword below defines (e.g. a risk score, or a count over a window the table does not have,
  such as failed logins in 40 minutes), use the fact name "undefined.<short_snake_case>" for it. Never invent f.* names.

OUTCOME (always said):
- decision: "approve it" -> APPROVE, "hold it (for the analysts)" -> HOLD, "decline it" -> DECLINE.
- reason: "as an account takeover" ACCOUNT_TAKEOVER, "as mule activity" MULE_ACTIVITY, "as a social engineering scam" SOCIAL_ENGINEERING_SCAM,
  "as card testing" CARD_TESTING, "as a dormant reactivation" DORMANT_REACTIVATION, "with no fraud reason" NONE.
- freeze: true only if it says "freeze the account"; otherwise false.
- stop: "don't check any further rules" -> true; "keep checking the rest" -> false.

KEYWORDS (the only facts you may use, besides undefined.*):
Event fields (read from the current event):
{_table(EVENT_FIELDS)}
Built-in facts:
{_table(BUILTIN_FACTS)}
Features ("before this event" windows include both ends; "earlier" excludes the current event unless stated):
{_table(FEATURES)}
Note: "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)" are the f.out_* / f.mins_since_out family; pick by the
window and by count / sum / minutes-since. "failed to log in N or more times in the M minutes before this event" -> f.failed_logins_Mm gte N
(only M = 20, 30, 45, 60 exist; 25 is f.failed_25m; any other M is undefined).

WORKED EXAMPLES
Text: "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."
Output: {{"when":{{"all":[{{"fact":"f.mins_since_sim_swap","op":"lte","value":60}},{{"fact":"counterparty.is_new","op":"eq","value":true}},{{"any":[{{"fact":"event.amount","op":"gte","value":50000}},{{"fact":"f.out_count_10m","op":"gte","value":1}}]}}]}},"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true,"stop":true}}

Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Output: {{"when":{{"all":[{{"fact":"f.failed_logins_45m","op":"gte","value":2}},{{"fact":"f.mins_since_sim_swap","op":"lte","value":60}}]}},"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false,"stop":false}}
"""


# ---------------------------------------------------------------- validation
def _check_condition(c, depth=0):
    if depth > 12 or not isinstance(c, dict):
        raise CompileError("bad condition node")
    keys = set(c)
    if keys == {"all"} or keys == {"any"}:
        kids = c.get("all", c.get("any"))
        if not isinstance(kids, list):
            raise CompileError("all/any must be a list")
        for k in kids:
            _check_condition(k, depth + 1)
    elif keys == {"not"}:
        _check_condition(c["not"], depth + 1)
    elif "fact" in keys and "op" in keys:
        if not isinstance(c["fact"], str) or c["op"] not in OPERATORS:
            raise CompileError("bad leaf")
        if c["op"] != "is_missing" and "value" not in c:
            raise CompileError("leaf without value")
        if c["op"] in ("in", "not_in", "contains_any") and not isinstance(c.get("value"), list):
            raise CompileError("list operator needs a list")
        if c["op"] in ("gt", "gte", "lt", "lte") and (
                not isinstance(c.get("value"), int) or isinstance(c.get("value"), bool)):
            raise CompileError("numeric operator needs an integer")
        f = c["fact"]
        # Only published keyword-table facts are valid.  In particular, do not
        # accept arbitrary event.* paths: the rule language defines a closed
        # set of event fields, and anything outside it must be represented as
        # undefined.* (which evaluates as a missing fact).
        known = f in EVENT_FIELDS or f in BUILTIN_FACTS or f in FEATURES
        if not known and not f.startswith("undefined."):
            raise CompileError(f"unknown fact {f}")
    else:
        raise CompileError("unrecognised node")


def _numbers_in(c, out):
    if "all" in c or "any" in c:
        for k in c.get("all", c.get("any")):
            _numbers_in(k, out)
    elif "not" in c:
        _numbers_in(c["not"], out)
    else:
        vals = c.get("value")
        for v in (vals if isinstance(vals, list) else [vals]):
            if isinstance(v, int) and not isinstance(v, bool):
                out.append(v)


def _validate(obj, text):
    if not isinstance(obj, dict):
        raise CompileError("not an object")
    for k in ("when", "decision", "reason", "stop"):
        if k not in obj:
            raise CompileError(f"missing {k}")
    _check_condition(obj["when"])
    if obj["decision"] not in DECISIONS or obj["reason"] not in REASONS:
        raise CompileError("bad outcome")
    if not isinstance(obj["stop"], bool):
        raise CompileError("bad stop")
    freeze = obj.get("freeze", False) is True and obj["decision"] == "DECLINE"
    # every integer in the compiled condition must appear in the text
    text_nums = {int(n) for n in re.findall(r"-?\d+", text)}
    nums = []
    _numbers_in(obj["when"], nums)
    for n in nums:
        if n not in text_nums:
            raise CompileError(f"number {n} not in text")
    return {"when": obj["when"], "decision": obj["decision"], "reason": obj["reason"],
            "freeze": freeze, "stop": obj["stop"]}


def _extract_json(s):
    s = s.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?", "", s).rstrip("`").strip()
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end < 0:
        raise CompileError("no JSON in reply")
    return json.loads(s[start:end + 1])


# ---------------------------------------------------------------- providers
_client = None


def _http():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(COMPILE_TIMEOUT_S + 1))
    return _client


_ANTHROPIC_TEMPERATURE_OK = True


async def _ask_anthropic(text, timeout):
    global _ANTHROPIC_TEMPERATURE_OK
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    base = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
    for _ in range(2):
        body = {"model": MODEL, "max_tokens": 2000,
                "system": [{"type": "text", "text": SYSTEM_PROMPT,
                            "cache_control": {"type": "ephemeral"}}],
                "messages": [{"role": "user", "content": f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"}]}
        if _ANTHROPIC_TEMPERATURE_OK:
            body["temperature"] = 0
        r = await _http().post(
            f"{base}/v1/messages",
            headers={"x-api-key": os.environ.get("ANTHROPIC_API_KEY", ""),
                     "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json=body, timeout=max(0.5, end - loop.time()))
        if r.status_code == 400 and "temperature" in r.text and _ANTHROPIC_TEMPERATURE_OK:
            _ANTHROPIC_TEMPERATURE_OK = False
            continue
        break
    r.raise_for_status()
    data = r.json()
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


async def _ask_openai(text, timeout):
    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    r = await _http().post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {os.environ.get('OPENAI_API_KEY', '')}"},
        json={"model": MODEL, "temperature": 0,
              "response_format": {"type": "json_object"},
              "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                           {"role": "user", "content": f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"}]},
        timeout=timeout)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


_MOCK = None
if os.environ.get("COMPILER_MOCK_FILE"):          # tests only: {text: compiled-body JSON}
    with open(os.environ["COMPILER_MOCK_FILE"], encoding="utf-8") as fh:
        _MOCK = json.load(fh)


async def _pick_cerebras_model(timeout):
    """Called when the configured model is rejected: choose the best served model."""
    global MODEL
    r = await _http().get("https://api.cerebras.ai/v1/models",
                          headers={"Authorization": f"Bearer {os.environ.get('CEREBRAS_API_KEY', '')}"},
                          timeout=timeout)
    r.raise_for_status()
    served = [m["id"] for m in r.json().get("data", [])]
    for m in CEREBRAS_PREFERENCE:
        if m in served:
            MODEL = m
            break
    else:
        if served:
            MODEL = served[0]
    log.warning("Cerebras model switched to %s (served: %s)", MODEL, served)


async def _ask_cerebras(text, timeout):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    for attempt in range(2):
        r = await _http().post(
            "https://api.cerebras.ai/v1/chat/completions",
            headers={"Authorization": f"Bearer {os.environ.get('CEREBRAS_API_KEY', '')}"},
            json={"model": MODEL, "temperature": 0, "max_tokens": 4096,
                  "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                               {"role": "user", "content": f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"}]},
            timeout=max(0.5, end - loop.time()))
        if r.status_code in (400, 404) and attempt == 0 and "model" in r.text.lower():
            await _pick_cerebras_model(max(0.5, end - loop.time()))
            continue
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    raise CompileError("no usable Cerebras model")


async def _ask(text, timeout):
    if _MOCK is not None:
        if text not in _MOCK:
            raise CompileError("mock has no entry for this text")
        return json.dumps(_MOCK[text])
    if PROVIDER == "cerebras":
        return await _ask_cerebras(text, timeout)
    if PROVIDER == "openai":
        return await _ask_openai(text, timeout)
    return await _ask_anthropic(text, timeout)


# ---------------------------------------------------------------- public API
_cache = {}          # text -> compiled rule body
_inflight = {}       # text -> asyncio.Task


async def _compile_text(text, deadline):
    loop = asyncio.get_running_loop()
    last = None
    for attempt in range(2):
        remaining = deadline - loop.time()
        if remaining < 0.5:
            break
        try:
            reply = await _ask(text, remaining)
            body = _validate(_extract_json(reply), text)
            _cache[text] = body
            return body
        except Exception as e:          # noqa: BLE001 - any failure -> retry once
            last = e
            log.warning("compile attempt %d failed: %r", attempt + 1, e)
    raise CompileError(f"could not compile: {last!r}")


def compile_text(text, deadline):
    """Return an awaitable for one rule text (shared if already in flight)."""
    if text in _cache:
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(_cache[text])
        return fut
    task = _inflight.get(text)
    if task is None or (task.done() and task.exception() is not None):
        task = asyncio.ensure_future(_compile_text(text, deadline))
        _inflight[text] = task
    return task


def prefetch(ruleset, budget_s=None):
    """Start compiling every rule text of a ruleset in the background."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + (budget_s or COMPILE_TIMEOUT_S)
    for r in ruleset.get("rules", []):
        if isinstance(r, dict) and isinstance(r.get("text"), str):
            t = compile_text(r["text"], deadline)
            if isinstance(t, asyncio.Task):
                t.add_done_callback(lambda tk: tk.exception())   # silence "never retrieved"


async def compile_ruleset(ruleset, budget_s=None):
    """Compile a whole ruleset. Raises CompileError on failure."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + (budget_s or COMPILE_TIMEOUT_S)
    rules = ruleset["rules"]
    try:
        bodies = await asyncio.wait_for(
            asyncio.gather(*(compile_text(r["text"], deadline) for r in rules)),
            timeout=max(0.1, deadline - loop.time()))
    except CompileError:
        raise
    except Exception as e:  # noqa: BLE001
        raise CompileError(repr(e))
    compiled = []
    for r, body in zip(rules, bodies):
        compiled.append({"id": r["id"], "priority": r["priority"], "enabled": r["enabled"], **body})
    compiled.sort(key=lambda r: (r["priority"], r["id"]))
    return {"version": ruleset["version"], "default": ruleset["default"], "rules": compiled}
