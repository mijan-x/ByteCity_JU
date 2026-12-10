"""Check the AI compiler against known rule texts (needs a real key in .env).

Usage: python tests/test_compiler.py [cases.json]
cases.json (optional, e.g. from teammates): [{"text": "...", "expected": {compiled body}}, ...]
"""
import asyncio, json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import compiler  # noqa: E402

N0 = json.load(open(os.path.join(os.path.dirname(__file__), "night0_mock_compiler.json"), encoding="utf-8"))
CASES = [{"text": t, "expected": b} for t, b in N0.items()]
if len(sys.argv) > 1:
    CASES += json.load(open(sys.argv[1], encoding="utf-8"))


def _undef(c):
    """Any undefined.* fact name is equivalent (it is always missing)."""
    if isinstance(c, dict):
        if "fact" in c and c.get("op") == "is_missing":
            c = dict(c, value=None)          # value is ignored for is_missing
        if "fact" in c and str(c["fact"]).startswith("undefined."):
            return dict(c, fact="undefined.*")
        return {k: _undef(v) for k, v in c.items()}
    if isinstance(c, list):
        return [_undef(x) for x in c]
    return c


def norm(b):
    return {"when": _undef(b["when"]), "decision": b["decision"], "reason": b["reason"],
            "freeze": bool(b.get("freeze")) and b["decision"] == "DECLINE", "stop": b["stop"]}


async def main():
    print(f"provider={compiler.PROVIDER} model={compiler.MODEL}")
    bad = 0
    for c in CASES:
        t0 = time.monotonic()
        try:
            got = await compiler._compile_text(c["text"], asyncio.get_running_loop().time() + 8)
        except Exception as e:  # noqa: BLE001
            got = f"ERROR {e!r}"
        dt = time.monotonic() - t0
        ok = isinstance(got, dict) and norm(got) == norm(c["expected"])
        bad += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {dt:4.1f}s  {c['text'][:90]}...")
        if not ok:
            print("   expected:", json.dumps(norm(c["expected"])))
            print("   got:     ", json.dumps(got if isinstance(got, str) else norm(got)))
    print(f"\n{bad} failing of {len(CASES)}  (model used: {compiler.MODEL})")

asyncio.run(main())
