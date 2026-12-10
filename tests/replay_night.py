"""Replay a Night_Watch_Night_*.json file against a running service and diff every graded field.

Usage: python tests/replay_night.py docs/Night_Watch_Night_0.json [BASE_URL]
       BASE_URL defaults to http://127.0.0.1:8000
The session_id is suffixed with a random tag so the same night can be replayed repeatedly.
"""
import asyncio
import copy
import json
import sys
import uuid

import httpx

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "error")


def diff(expected_status, expected, got_status, got):
    problems = []
    if expected_status != got_status:
        problems.append(f"status {got_status} != expected {expected_status}")
    for k in GRADED:
        if k in expected and expected.get(k) != got.get(k):
            problems.append(f"{k}: got {got.get(k)!r} expected {expected.get(k)!r}")
    for k, v in (expected.get("facts") or {}).items():
        gv = (got.get("facts") or {}).get(k, "<absent>")
        if gv != v:
            problems.append(f"facts.{k}: got {gv!r} expected {v!r}")
    return problems


async def main(path, base):
    night = json.load(open(path, encoding="utf-8"))
    tag = uuid.uuid4().hex[:6]
    deliveries = night["deliveries"]
    orders = {i: w["order"] for i, w in enumerate(w for w in night.get("waves", []) if w["kind"] == "ooo")}
    failures = 0
    async with httpx.AsyncClient(base_url=base, timeout=10) as client:
        async def send(d):
            ev = copy.deepcopy(d["event"])
            ev["session_id"] = f"{ev['session_id']}-{tag}"
            r = await client.post("/decide", json=ev)
            return d, r.status_code, r.json()

        i = 0
        while i < len(deliveries):
            d = deliveries[i]
            if d.get("wave") == "ooo":
                block = d.get("block", 0)
                group = []
                while i < len(deliveries) and deliveries[i].get("wave") == "ooo" and deliveries[i].get("block", 0) == block:
                    group.append(deliveries[i]); i += 1
                order = orders.get(block, [g["event"]["seq"] for g in group])
                by_seq = {g["event"]["seq"]: g for g in group}
                tasks = []
                for s in order:
                    tasks.append(asyncio.create_task(send(by_seq[s])))
                    await asyncio.sleep(0.05)
                results = await asyncio.gather(*tasks)
            else:
                results = [await send(d)]
                i += 1
            for dd, st, body in results:
                p = diff(dd["status"], dd["body"], st, body)
                seq = dd["event"]["seq"]
                if p:
                    failures += 1
                    print(f"FAIL seq {seq} {dd['event']['type']}: " + "; ".join(p))
                else:
                    print(f"ok   seq {seq} {dd['event']['type']}")
    print(f"\n{failures} failing deliveries out of {len(deliveries)}")
    return failures


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000")) else 0)
