"""Hand-made mechanics checks. Run the server with COMPILER_MOCK_FILE=tests/all_mock.json."""
import asyncio, json, sys, uuid
import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
        "home_geo": "Dhaka", "account_age_days": 100, "last_active_days": 1}
CUST2 = dict(CUST, id="C-2")
fails = 0

def check(name, cond, info=""):
    global fails
    if not cond:
        fails += 1
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  -> {info}"))

def ts(m, s=0):
    return f"2026-12-10T23:{m:02d}:{s:02d}+06:00"

def start(sid, cap=1, rules=None):
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
            "config": {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00",
                       "hold_capacity_per_hour": cap, "gap_timeout_ms": 1500,
                       "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                                    {"account_id": "A-2", "customer_id": "C-2", "balance": 0}],
                       "rules": {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"},
                                 "rules": rules or []}}}

def tr(sid, seq, minute, amount, rail="NPSB", payee="X-9", cust=CUST, acc="A-1"):
    return {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(minute), "received_at": ts(minute),
            "customer": cust, "account_id": acc, "amount": amount, "rail": rail, "device_id": "D-1",
            "geo": "Dhaka", "counterparty": {"account_id": payee, "bank": "B", "name": "N", "first_seen": None}}

RULES = [{"id": "R-A", "priority": 10, "enabled": True, "text": "TEST: decline and freeze when amount is 5000 or more"},
         {"id": "R-B", "priority": 20, "enabled": True, "text": "TEST: hold when amount is 1000 or more"}]

async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=10) as c:
        post = lambda ev: c.post("/decide", json=ev)
        sid = "T-" + uuid.uuid4().hex[:6]

        # --- validation
        r = await c.post("/decide", content=b"{not json")
        check("malformed json", (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"}), r.text)
        r = await post({"session_id": sid, "seq": 2, "type": "LOGIN", "ts": ts(1), "received_at": ts(1)})
        check("unknown session", r.json() == {"error": "UNKNOWN_SESSION"} or r.json() == {"error": "MISSING_FIELD"}, r.text)
        r = await post(start(sid, cap=1, rules=RULES))
        check("session start ACK", r.status_code == 200 and r.json()["decision"] == "ACK", r.text)
        bad = tr(sid, 2, 1, 100); bad["amount"] = -5
        r = await post(bad); check("negative amount", r.json() == {"error": "INVALID_FIELD"}, r.text)
        bad = tr(sid, 2, 1, 100); bad["rail"] = "SWIFT"
        r = await post(bad); check("bad rail", r.json() == {"error": "INVALID_FIELD"}, r.text)
        bad = tr(sid, 2, 1, 100); del bad["geo"]
        r = await post(bad); check("missing geo", r.json() == {"error": "MISSING_FIELD"}, r.text)
        bad = tr(sid, 2, 1, 100); bad["type"] = "WIRE"
        r = await post(bad); check("unknown type", r.json() == {"error": "UNKNOWN_TYPE"}, r.text)
        bad = tr(sid, 2, 1, 100, acc="A-404")
        r = await post(bad); check("unknown account", r.json() == {"error": "UNKNOWN_ACCOUNT"}, r.text)
        bad = tr(sid, 2, 1, 100, rail="INTERNAL", payee="A-404")
        r = await post(bad); check("unknown internal payee", r.json() == {"error": "UNKNOWN_ACCOUNT"}, r.text)

        # --- ledger: small transfer approved (seq 2)
        r = await post(tr(sid, 2, 1, 500))
        j = r.json(); check("approve small", j["decision"] == "APPROVE" and j["balance_after"] == 9500, j)
        # duplicate -> same answer ; different payload -> 409
        r2 = await post(tr(sid, 2, 1, 500)); check("duplicate same body", r2.json() == j, r2.text)
        r3 = await post(tr(sid, 2, 1, 501)); check("payload mismatch", (r3.status_code, r3.json()) == (409, {"error": "PAYLOAD_MISMATCH"}), r3.text)
        # hold (seq 3) uses capacity 1
        r = await post(tr(sid, 3, 2, 1000)); j = r.json()
        check("hold reserves", j["decision"] == "HOLD" and j["balance_after"] == 8500 and j["matched_rules"] == ["R-B"], j)
        # second hold same hour -> capacity exceeded -> APPROVE
        r = await post(tr(sid, 4, 3, 1200)); j = r.json()
        check("capacity exceeded", j["decision"] == "APPROVE" and j["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
              and j["matched_rules"] == ["R-B"] and j["balance_after"] == 7300, j)
        # LEGIT verdict on seq 3 -> captured (available unchanged)
        r = await post({"session_id": sid, "seq": 5, "type": "ANALYST_VERDICT", "ts": ts(4), "received_at": ts(4), "ref_seq": 3, "verdict": "FRAUD"})
        check("verdict ACK", r.json()["decision"] == "ACK", r.text)
        r = await post(tr(sid, 6, 5, 10, payee="X-77")); j = r.json()
        check("fraud verdict released hold", j["balance_after"] == 8290 and j["decision"] == "APPROVE", j)
        # insufficient funds
        r = await post(tr(sid, 7, 6, 999999)); j = r.json()
        check("insufficient funds", j["decision"] == "DECLINE" and j["reason_codes"] == ["INSUFFICIENT_FUNDS"] and j["matched_rules"] == [], j)
        # decline + freeze
        r = await post(tr(sid, 8, 7, 6000)); j = r.json()
        check("decline freeze", j["decision"] == "DECLINE" and j["actions"] == [{"type": "FREEZE", "account_id": "A-1"}], j)
        r = await post(tr(sid, 9, 8, 10)); j = r.json()
        check("frozen afterwards", j["reason_codes"] == ["ACCOUNT_FROZEN"], j)
        # money in still credited to frozen account
        r = await post({"session_id": sid, "seq": 10, "type": "SALARY_CREDIT", "ts": ts(9), "received_at": ts(9),
                        "customer": CUST, "account_id": "A-1", "amount": 100, "source": "ACME"}); j = r.json()
        check("credit into frozen", j["decision"] == "APPROVE" and j["balance_after"] == 8390, j)

        # --- gaps: send 12 before 11, then drop 13 and send 14
        t12 = asyncio.create_task(post({"session_id": sid, "seq": 12, "type": "SIM_SWAP", "ts": ts(11), "received_at": ts(11), "customer": CUST}))
        await asyncio.sleep(0.05)
        r11 = await post({"session_id": sid, "seq": 11, "type": "SIM_SWAP", "ts": ts(10), "received_at": ts(10), "customer": CUST})
        r12 = await t12
        check("ooo pair", r11.status_code == 200 and r12.status_code == 200, (r11.text, r12.text))
        import time
        t0 = time.monotonic()
        r = await post({"session_id": sid, "seq": 14, "type": "SIM_SWAP", "ts": ts(13), "received_at": ts(13), "customer": CUST})
        waited = time.monotonic() - t0
        check("gap timeout ~1.5s", r.status_code == 200 and 1.3 < waited < 3, f"{waited:.2f}s {r.text}")
        r = await post({"session_id": sid, "seq": 13, "type": "SIM_SWAP", "ts": ts(12), "received_at": ts(12), "customer": CUST})
        check("late copy is stale", (r.status_code, r.json()) == (409, {"error": "STALE_SEQ"}), r.text)

        # --- INTERNAL transfer credits receiver (new session, no rules)
        s2 = "T-" + uuid.uuid4().hex[:6]
        await post(start(s2))
        r = await post(tr(s2, 2, 1, 300, rail="INTERNAL", payee="A-2")); j = r.json()
        check("internal approve", j["balance_after"] == 9700, j)
        r = await post(tr(s2, 3, 2, 300, cust=CUST2, acc="A-2", payee="X-1")); j = r.json()
        check("receiver credited", j["decision"] == "APPROVE" and j["balance_after"] == 0, j)
    print(f"\n{fails} failures")
    return fails

sys.exit(1 if asyncio.run(main()) else 0)
