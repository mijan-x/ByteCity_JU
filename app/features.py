"""Built-in facts and f.* features (Rule Language §1.5, §1.6, §2).

History = every valid, non-duplicate event already processed this night, in seq order.
Each history record is a dict: {"seq", "type", "ts" (epoch s), "ev" (payload)}.
Windows "in the W minutes before this event" are ts in [t - W*60, t], both ends included.
"""
from .timeutil import dhaka_hour, dhaka_date, parse_date

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MISSING = None


def get_path(ev, path):
    cur = ev
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return cur


def _key(ev, key):
    """Feature keys: account, customer, card, device, payee."""
    return {
        "account": lambda e: e.get("account_id"),
        "customer": lambda e: get_path(e, "customer.id"),
        "card": lambda e: e.get("card_id"),
        "device": lambda e: e.get("device_id"),
        "payee": lambda e: get_path(e, "counterparty.account_id"),
    }[key](ev)


def _typed(v):
    """Distinct-count identity: values of different JSON types differ."""
    return (type(v).__name__, v)


class FeatureCtx:
    def __init__(self, history, cur, ts):
        self.history = history      # earlier events (current excluded)
        self.cur = cur              # current payload
        self.t = ts                 # current epoch

    def _select(self, types, key, minutes=None, where=None, include_current=False):
        """Events of `types` sharing the current event's `key`, optionally in window.
        Returns None if the current event has no value at the key."""
        kv = _key(self.cur, key)
        if kv is None:
            return None
        out = []
        lo = self.t - minutes * 60 if minutes is not None else None
        for h in self.history:
            if h["type"] not in types:
                continue
            hv = _key(h["ev"], key)
            if hv is None or _typed(hv) != _typed(kv):
                continue
            if lo is not None and not (lo <= h["ts"] <= self.t):
                continue
            if where and not where(h["ev"]):
                continue
            out.append(h)
        if include_current and self.cur.get("type") in types and (not where or where(self.cur)):
            out.append({"type": self.cur.get("type"), "ts": self.t, "ev": self.cur})
        return out

    # aggregators -----------------------------------------------------------
    def count(self, *a, **k):
        s = self._select(*a, **k)
        return None if s is None else len(s)

    def distinct(self, field, *a, **k):
        s = self._select(*a, **k)
        if s is None:
            return None
        vals = {_typed(get_path(h["ev"], field)) for h in s if get_path(h["ev"], field) is not None}
        return len(vals)

    def sum_amount(self, *a, **k):
        s = self._select(*a, **k)
        if s is None:
            return None
        return sum(h["ev"]["amount"] for h in s
                   if isinstance(h["ev"].get("amount"), int) and not isinstance(h["ev"].get("amount"), bool))

    def max_amount(self, *a, **k):
        s = self._select(*a, **k)
        if s is None:
            return None
        vals = [h["ev"]["amount"] for h in s
                if isinstance(h["ev"].get("amount"), int) and not isinstance(h["ev"].get("amount"), bool)]
        return max(vals) if vals else None

    def latest(self, types, key, where=None):
        s = self._select(types, key, where=where)
        if not s:
            return None
        return max(s, key=lambda h: (h["ts"], h.get("seq", 0)))

    def mins_since(self, types, key, where=None):
        h = self.latest(types, key, where)
        return None if h is None else (self.t - h["ts"]) // 60

    def latest_field(self, types, key, field, where=None):
        h = self.latest(types, key, where)
        return None if h is None else get_path(h["ev"], field)


def _failed(e):
    return e.get("success") is False


def _new_payee(e):
    return get_path(e, "counterparty.first_seen") is None


def _big(e):
    a = e.get("amount")
    return isinstance(a, int) and not isinstance(a, bool) and a >= 10000


def _small(e):
    a = e.get("amount")
    return isinstance(a, int) and not isinstance(a, bool) and a <= 100


FEATURE_FUNCS = {
    "f.agents_90m": lambda c: c.distinct("agent_id", ("MFS_CASHOUT",), "account", 90, include_current=True),
    "f.bills_20m": lambda c: c.count(("BILL_PAY",), "account", 20),
    "f.card_30m": lambda c: c.count(("CARD_TXN",), "card", 30),
    "f.card_cnt_5m": lambda c: c.count(("CARD_TXN",), "card", 5),
    "f.card_count_10m": lambda c: c.count(("CARD_TXN",), "card", 10),
    "f.card_max_120m": lambda c: c.max_amount(("CARD_TXN",), "card", 120, include_current=True),
    "f.card_max_30m": lambda c: c.max_amount(("CARD_TXN",), "card", 30),
    "f.card_txn_15m": lambda c: c.count(("CARD_TXN",), "card", 15),
    "f.cash_count_60m": lambda c: c.count(("MFS_CASHOUT",), "customer", 60),
    "f.cash_max_45m": lambda c: c.max_amount(("MFS_CASHOUT",), "account", 45),
    "f.cashouts_10m": lambda c: c.count(("MFS_CASHOUT",), "account", 10),
    "f.cp_senders_30m": lambda c: c.distinct("account_id", ("TRANSFER",), "payee", 30, include_current=True),
    "f.cust_amt_60m": lambda c: c.sum_amount(("TRANSFER", "LOGIN"), "customer", 60),
    "f.dev_big_60m": lambda c: c.count(("TRANSFER", "MFS_CASHOUT"), "device", 60, where=_big),
    "f.dev_fail_30m": lambda c: c.count(("LOGIN",), "device", 30, where=_failed),
    "f.dev_people_60m": lambda c: c.distinct("customer.id", ("LOGIN", "TRANSFER"), "device", 60),
    "f.devices_60m": lambda c: c.distinct("device_id", ("LOGIN",), "customer", 60),
    "f.failed_25m": lambda c: c.count(("LOGIN",), "customer", 25, where=_failed),
    "f.last_memo": lambda c: c.latest_field(("TRANSFER",), "account", "memo"),
    "f.last_out_memo": lambda c: c.latest_field(("TRANSFER", "MFS_CASHOUT"), "account", "memo"),
    "f.last_reset_method": lambda c: c.latest_field(("PASSWORD_RESET",), "customer", "method"),
    "f.mins_since_device_change": lambda c: c.mins_since(("DEVICE_CHANGE",), "customer"),
    "f.mins_since_fail": lambda c: c.mins_since(("LOGIN",), "customer", where=_failed),
    "f.mins_since_login": lambda c: c.mins_since(("LOGIN",), "customer", where=lambda e: e.get("success") is True),
    "f.mins_since_out": lambda c: c.mins_since(OUT_TYPES, "account"),
    "f.mins_since_reset": lambda c: c.mins_since(("PASSWORD_RESET",), "customer"),
    "f.mins_since_sim_swap": lambda c: c.mins_since(("SIM_SWAP",), "customer"),
    "f.new_device": lambda c: c.latest_field(("DEVICE_CHANGE",), "customer", "new_device_id"),
    "f.out_cnt_60m": lambda c: c.count(OUT_TYPES, "account", 60),
    "f.out_new_sum_90m": lambda c: c.sum_amount(("TRANSFER",), "account", 90, where=_new_payee),
    "f.out_sum_30m_inc": lambda c: c.sum_amount(OUT_TYPES, "account", 30, include_current=True),
    "f.payers_60m": lambda c: c.distinct("account_id", ("TRANSFER",), "payee", 60),
    "f.senders_15m": lambda c: c.distinct("account_id", ("TRANSFER",), "payee", 15, include_current=True),
    "f.senders_to_cp_60m": lambda c: c.distinct("account_id", ("TRANSFER",), "payee", 60, include_current=True),
    "f.small_card_10m": lambda c: c.count(("CARD_TXN",), "card", 10, where=_small),
    "f.tr_max_60m": lambda c: c.max_amount(("TRANSFER",), "account", 60),
}
for _n in (20, 30, 45, 60):
    FEATURE_FUNCS[f"f.failed_logins_{_n}m"] = (
        lambda n: lambda c: c.count(("LOGIN",), "customer", n, where=_failed))(_n)
for _n in (10, 15, 20, 25, 30):
    FEATURE_FUNCS[f"f.out_count_{_n}m"] = (lambda n: lambda c: c.count(OUT_TYPES, "account", n))(_n)
for _n in (15, 30, 60, 90):
    FEATURE_FUNCS[f"f.out_sum_{_n}m"] = (lambda n: lambda c: c.sum_amount(OUT_TYPES, "account", n))(_n)


class FactResolver:
    """Lazily resolves any fact keyword for the current (money-out) event."""

    def __init__(self, session, history, ev, ts, available_before):
        self.s = session
        self.ev = ev
        self.ts = ts
        self.available_before = available_before
        self.ctx = FeatureCtx(history, ev, ts)
        self.history = history
        self._memo = {}

    def get(self, name):
        if name in self._memo:
            return self._memo[name]
        v = self._compute(name)
        self._memo[name] = v
        return v

    def _compute(self, name):
        ev = self.ev
        if name.startswith("event."):
            return get_path(ev, name[len("event."):])
        if name in FEATURE_FUNCS:
            return FEATURE_FUNCS[name](self.ctx)
        t = ev.get("type")
        if name == "account.balance":
            return self.available_before
        if name == "txn.hour":
            return dhaka_hour(self.ts)
        if name == "txn.geo_is_home":
            if "geo" not in ev or ev.get("geo") is None:
                return None
            return ev.get("geo") == get_path(ev, "customer.home_geo")
        if name == "txn.amount_pct_of_monthly_avg":
            avg = get_path(ev, "customer.avg_monthly_out")
            if not isinstance(avg, int):
                return None
            return (ev["amount"] * 100) // max(1, avg)
        if t != "TRANSFER":
            return None                 # remaining facts are TRANSFER only
        cp = ev.get("counterparty") or {}
        if name == "counterparty.is_new":
            return cp.get("first_seen") is None
        if name == "counterparty.first_seen_days":
            d = parse_date(cp.get("first_seen"))
            return None if d is None else (dhaka_date(self.ts) - d).days
        if name == "counterparty.confirmed_fraud":
            return cp.get("account_id") in self.s.confirmed_fraud
        if name == "counterparty.mins_since_beneficiary_add":
            payee = cp.get("account_id")
            cust = get_path(ev, "customer.id")
            best = None
            for h in self.history:
                if (h["type"] == "BENEFICIARY_ADD"
                        and get_path(h["ev"], "beneficiary.account_id") == payee
                        and get_path(h["ev"], "customer.id") == cust):
                    if best is None or h["ts"] >= best:
                        best = h["ts"]
            return None if best is None else (self.ts - best) // 60
        return None                     # not in the keyword table -> missing
