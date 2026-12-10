"""Request validation (Problem Statement §7 and §8.4).

validate_event(payload) -> (error_code | None).  Session-dependent checks
(UNKNOWN_SESSION, UNKNOWN_ACCOUNT, duplicates, stale seqs) live in session.py.
"""
from .timeutil import parse_ts, parse_date

EVENT_TYPES = {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
}
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT

RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}


class Invalid(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---- primitive checkers -------------------------------------------------
def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _str(v):
    if not isinstance(v, str):
        raise Invalid("INVALID_FIELD")


def _int(v, minimum=None):
    if not _is_int(v) or (minimum is not None and v < minimum):
        raise Invalid("INVALID_FIELD")


def _bool(v):
    if not isinstance(v, bool):
        raise Invalid("INVALID_FIELD")


def _enum(v, allowed):
    if not isinstance(v, str) or v not in allowed:
        raise Invalid("INVALID_FIELD")


def _ts(v):
    if parse_ts(v) is None:
        raise Invalid("INVALID_FIELD")


def _obj(v):
    if not isinstance(v, dict):
        raise Invalid("INVALID_FIELD")


def _require(obj, *keys):
    """MISSING_FIELD if any key is absent or null."""
    for k in keys:
        if k not in obj or obj[k] is None:
            raise Invalid("MISSING_FIELD")


# ---- blocks -------------------------------------------------------------
def _customer(c):
    _obj(c)
    _require(c, "id", "segment", "age_band", "account_age_days",
             "last_active_days", "avg_monthly_out", "home_geo")
    _str(c["id"])
    _enum(c["segment"], SEGMENTS)
    _enum(c["age_band"], AGE_BANDS)
    _int(c["account_age_days"], 0)
    _int(c["last_active_days"], 0)
    _int(c["avg_monthly_out"], 0)
    _str(c["home_geo"])


def _amount(ev):
    _int(ev["amount"], 1)


def _ruleset(rs):
    _obj(rs)
    _require(rs, "version", "default", "rules")
    _str(rs["version"])
    _obj(rs["default"])
    _require(rs["default"], "decision", "reason")
    _enum(rs["default"]["decision"], DECISIONS)
    _enum(rs["default"]["reason"], REASONS)
    if not isinstance(rs["rules"], list):
        raise Invalid("INVALID_FIELD")
    for r in rs["rules"]:
        _obj(r)
        _require(r, "id", "priority", "enabled", "text")
        _str(r["id"])
        _int(r["priority"])
        _bool(r["enabled"])
        _str(r["text"])


def _config(cfg):
    _obj(cfg)
    _require(cfg, "night_start", "night_end", "hold_capacity_per_hour",
             "gap_timeout_ms", "accounts", "rules")
    _ts(cfg["night_start"])
    _ts(cfg["night_end"])
    _int(cfg["hold_capacity_per_hour"], 0)
    _int(cfg["gap_timeout_ms"], 0)
    if not isinstance(cfg["accounts"], list):
        raise Invalid("INVALID_FIELD")
    for a in cfg["accounts"]:
        _obj(a)
        _require(a, "account_id", "customer_id", "balance")
        _str(a["account_id"])
        _str(a["customer_id"])
        _int(a["balance"])
    _ruleset(cfg["rules"])


# ---- per type -----------------------------------------------------------
def _check_type_fields(t, ev):
    if t == "SESSION_START":
        _require(ev, "config")
        _config(ev["config"])
    elif t == "SESSION_END":
        pass
    elif t == "RULES_UPDATE":
        _require(ev, "rules")
        _ruleset(ev["rules"])
    elif t == "ANALYST_VERDICT":
        _require(ev, "ref_seq", "verdict")
        _int(ev["ref_seq"], 1)
        _enum(ev["verdict"], VERDICTS)
    elif t == "SIM_SWAP":
        _require(ev, "customer")
        _customer(ev["customer"])
    elif t == "LOGIN":
        _require(ev, "customer", "device_id", "geo", "success")
        _customer(ev["customer"])
        _str(ev["device_id"]); _str(ev["geo"]); _bool(ev["success"])
    elif t == "DEVICE_CHANGE":
        _require(ev, "customer", "old_device_id", "new_device_id")
        _customer(ev["customer"])
        _str(ev["old_device_id"]); _str(ev["new_device_id"])
    elif t == "PASSWORD_RESET":
        _require(ev, "customer", "device_id", "method")
        _customer(ev["customer"])
        _str(ev["device_id"]); _str(ev["method"])
    elif t == "BENEFICIARY_ADD":
        _require(ev, "customer", "beneficiary")
        _customer(ev["customer"])
        b = ev["beneficiary"]
        _obj(b)
        _require(b, "account_id", "bank", "name")
        _str(b["account_id"]); _str(b["bank"]); _str(b["name"])
    elif t == "SALARY_CREDIT":
        _require(ev, "customer", "account_id", "amount", "source")
        _customer(ev["customer"])
        _str(ev["account_id"]); _amount(ev); _str(ev["source"])
    elif t == "REMITTANCE_IN":
        _require(ev, "customer", "account_id", "amount", "source_country")
        _customer(ev["customer"])
        _str(ev["account_id"]); _amount(ev); _str(ev["source_country"])
    elif t == "BILL_PAY":
        _require(ev, "customer", "account_id", "amount", "biller_category")
        _customer(ev["customer"])
        _str(ev["account_id"]); _amount(ev); _str(ev["biller_category"])
    elif t == "CARD_TXN":
        _require(ev, "customer", "account_id", "amount", "card_id", "merchant", "entry_mode")
        _customer(ev["customer"])
        _str(ev["account_id"]); _amount(ev); _str(ev["card_id"])
        m = ev["merchant"]
        _obj(m)
        _require(m, "id", "category", "country")
        _str(m["id"]); _str(m["category"]); _str(m["country"])
        _enum(ev["entry_mode"], ENTRY_MODES)
    elif t == "MFS_CASHOUT":
        _require(ev, "customer", "account_id", "amount", "agent_id", "geo")
        _customer(ev["customer"])
        _str(ev["account_id"]); _amount(ev); _str(ev["agent_id"]); _str(ev["geo"])
        if ev.get("memo") is not None:
            _str(ev["memo"])
    elif t == "TRANSFER":
        _require(ev, "customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty")
        _customer(ev["customer"])
        _str(ev["account_id"]); _amount(ev)
        _enum(ev["rail"], RAILS)
        _str(ev["device_id"]); _str(ev["geo"])
        cp = ev["counterparty"]
        _obj(cp)
        _require(cp, "account_id", "bank", "name")
        if "first_seen" not in cp:          # key required, value may be null
            raise Invalid("MISSING_FIELD")
        _str(cp["account_id"]); _str(cp["bank"]); _str(cp["name"])
        if cp["first_seen"] is not None and parse_date(cp["first_seen"]) is None:
            raise Invalid("INVALID_FIELD")
        if ev.get("memo") is not None:
            _str(ev["memo"])


def validate_event(ev):
    """Return None if the event is structurally valid, else an error code."""
    try:
        if not isinstance(ev, dict):
            raise Invalid("MALFORMED_JSON")
        _require(ev, "session_id", "seq", "type", "ts", "received_at")
        _str(ev["session_id"])
        _int(ev["seq"], 1)
        if not isinstance(ev["type"], str):
            raise Invalid("INVALID_FIELD")
        if ev["type"] not in EVENT_TYPES:
            raise Invalid("UNKNOWN_TYPE")
        _ts(ev["ts"])
        _ts(ev["received_at"])
        if parse_ts(ev["received_at"]) < parse_ts(ev["ts"]):
            raise Invalid("INVALID_FIELD")
        if ev["type"] == "SESSION_START" and ev["seq"] != 1:
            raise Invalid("INVALID_FIELD")
        _check_type_fields(ev["type"], ev)
    except Invalid as e:
        return e.code
    return None
