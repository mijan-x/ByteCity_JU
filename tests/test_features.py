"""Unit tests for f.* features and built-in facts. Run: python tests/test_features.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.features import FEATURE_FUNCS, FeatureCtx, FactResolver  # noqa: E402
from app.timeutil import parse_ts  # noqa: E402

fails = 0
def check(name, got, exp):
    global fails
    ok = got == exp and type(got) is type(exp)
    fails += not ok
    print(("ok   " if ok else "FAIL ") + f"{name}: got {got!r} expected {exp!r}")

C1 = {"id": "C-1", "home_geo": "Dhaka", "avg_monthly_out": 20000}
C2 = {"id": "C-2", "home_geo": "Khulna", "avg_monthly_out": 0}
T = lambda hm: parse_ts(f"2026-12-10T{hm}:00+06:00")

hist_ev = [
    {"seq": 2, "type": "LOGIN", "ts": "22:00", "customer": C1, "device_id": "D-1", "success": False},
    {"seq": 3, "type": "LOGIN", "ts": "22:15", "customer": C1, "device_id": "D-2", "success": False},
    {"seq": 4, "type": "LOGIN", "ts": "22:20", "customer": C1, "device_id": "D-1", "success": True},
    {"seq": 5, "type": "SIM_SWAP", "ts": "22:21", "customer": C1},
    {"seq": 6, "type": "TRANSFER", "ts": "22:30", "customer": C1, "account_id": "A-1", "amount": 12000,
     "device_id": "D-1", "counterparty": {"account_id": "X-1", "first_seen": None}, "memo": "rent"},
    {"seq": 7, "type": "TRANSFER", "ts": "22:40", "customer": C2, "account_id": "A-2", "amount": 300,
     "device_id": "D-1", "counterparty": {"account_id": "X-1", "first_seen": "2026-01-01"}},
    {"seq": 8, "type": "MFS_CASHOUT", "ts": "22:45", "customer": C1, "account_id": "A-1", "amount": 5000, "agent_id": "AG-1"},
    {"seq": 9, "type": "CARD_TXN", "ts": "22:50", "customer": C1, "account_id": "A-1", "amount": 50, "card_id": "K-1"},
    {"seq": 10, "type": "CARD_TXN", "ts": "22:55", "customer": C1, "account_id": "A-1", "amount": 900, "card_id": "K-1"},
    {"seq": 11, "type": "BENEFICIARY_ADD", "ts": "22:58", "customer": C1, "beneficiary": {"account_id": "X-1"}},
]
history = [{"seq": e["seq"], "type": e["type"], "ts": T(e["ts"]), "ev": e} for e in hist_ev]

cur = {"seq": 12, "type": "TRANSFER", "customer": C1, "account_id": "A-1", "amount": 7000, "device_id": "D-1",
       "geo": "Rajshahi", "rail": "NPSB", "counterparty": {"account_id": "X-1", "first_seen": "2026-12-01"}}
t = T("23:00")
ctx = FeatureCtx(history, cur, t)
f = lambda n: FEATURE_FUNCS[n](ctx)

check("failed_logins_60m (22:00 is exactly 60 min, included)", f("f.failed_logins_60m"), 2)
check("failed_logins_45m (22:15 included, 22:00 not)", f("f.failed_logins_45m"), 1)
check("failed_logins_30m", f("f.failed_logins_30m"), 0)
check("mins_since_sim_swap", f("f.mins_since_sim_swap"), 39)
check("mins_since_login (success only)", f("f.mins_since_login"), 40)
check("mins_since_fail", f("f.mins_since_fail"), 45)
check("out_count_10m (cardTxn 22:50 inclusive, 22:55)", f("f.out_count_10m"), 2)
check("out_count_15m", f("f.out_count_15m"), 3)
check("out_sum_30m (A-1 only)", f("f.out_sum_30m"), 12000 + 5000 + 50 + 900)
check("out_sum_30m_inc (+current)", f("f.out_sum_30m_inc"), 12000 + 5000 + 50 + 900 + 7000)
check("out_new_sum_90m (first_seen null only)", f("f.out_new_sum_90m"), 12000)
check("tr_max_60m", f("f.tr_max_60m"), 12000)
check("mins_since_out", f("f.mins_since_out"), 5)
check("senders_15m (current counts, X-1 from A-2 at 22:40 out of window)", f("f.senders_15m"), 1)
check("senders_to_cp_60m (A-1, A-2)", f("f.senders_to_cp_60m"), 2)
check("payers_60m (earlier only)", f("f.payers_60m"), 2)
check("cp_senders_30m (A-2 at 22:40 + current A-1)", f("f.cp_senders_30m"), 2)
check("dev_people_60m (C-1, C-2 on D-1)", f("f.dev_people_60m"), 2)
check("dev_big_60m (12000 transfer on D-1)", f("f.dev_big_60m"), 1)
check("dev_fail_30m (D-1 fails in 30 min)", f("f.dev_fail_30m"), 0)
check("devices_60m (D-1, D-2)", f("f.devices_60m"), 2)
check("last_memo", f("f.last_memo"), "rent")
check("last_out_memo (latest is cash-out, no memo -> missing)", f("f.last_out_memo"), None)
check("cash_max_45m", f("f.cash_max_45m"), 5000)
check("card_30m on a TRANSFER (no card_id -> missing)", f("f.card_30m"), None)
check("agents_90m on TRANSFER (current has account; A-1 cash-out agent)", f("f.agents_90m"), 1)
check("cust_amt_60m (transfers+logins of C-1 with amount)", f("f.cust_amt_60m"), 12000)
check("mins_since_reset (none)", f("f.mins_since_reset"), None)

# card features from a CARD_TXN viewpoint
card = {"seq": 12, "type": "CARD_TXN", "customer": C1, "account_id": "A-1", "amount": 30, "card_id": "K-1"}
cc = FeatureCtx(history, card, T("23:00"))
check("small_card_10m (50 at 22:50 inclusive)", FEATURE_FUNCS["f.small_card_10m"](cc), 1)
check("card_count_10m", FEATURE_FUNCS["f.card_count_10m"](cc), 2)
check("card_cnt_5m (22:55 inclusive)", FEATURE_FUNCS["f.card_cnt_5m"](cc), 1)
check("card_max_120m (current counts)", FEATURE_FUNCS["f.card_max_120m"](cc), 900)
check("card_max_30m", FEATURE_FUNCS["f.card_max_30m"](cc), 900)

class S: confirmed_fraud = {"X-1"}
r = FactResolver(S(), history, cur, t, 54321)
check("account.balance", r.get("account.balance"), 54321)
check("txn.hour", r.get("txn.hour"), 23)
check("txn.geo_is_home", r.get("txn.geo_is_home"), False)
check("txn.amount_pct_of_monthly_avg", r.get("txn.amount_pct_of_monthly_avg"), 35)
check("counterparty.is_new", r.get("counterparty.is_new"), False)
check("counterparty.first_seen_days", r.get("counterparty.first_seen_days"), 9)
check("counterparty.confirmed_fraud", r.get("counterparty.confirmed_fraud"), True)
check("counterparty.mins_since_beneficiary_add", r.get("counterparty.mins_since_beneficiary_add"), 2)
check("event.rail", r.get("event.rail"), "NPSB")
check("event.memo absent -> missing", r.get("event.memo"), None)
check("unknown keyword -> missing", r.get("undefined.risk_score"), None)
c2 = dict(cur, customer=C2)
check("pct with avg 0 uses max(1, avg)", FactResolver(S(), history, c2, t, 0).get("txn.amount_pct_of_monthly_avg"), 700000)
print(f"\n{fails} failures")
