"""Condition evaluation and rule-engine run (Rule Language §1.3-1.4)."""
import unicodedata

from .keywords import ECHO_FACTS

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _jtype(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "int" if v.is_integer() else "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    return "obj"


def _jeq(a, b):
    return _jtype(a) == _jtype(b) and a == b


def _is_num(v):
    return _jtype(v) == "int"


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fact_value, op, value):
    if op == "is_missing":
        return fact_value is None
    if fact_value is None:
        return False
    if op == "eq":
        return _jeq(fact_value, value)
    if op == "neq":
        return _jtype(fact_value) == _jtype(value) and fact_value != value
    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_num(fact_value) and _is_num(value)):
            return False
        return {"gt": fact_value > value, "gte": fact_value >= value,
                "lt": fact_value < value, "lte": fact_value <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(_jeq(fact_value, el) for el in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fact_value, str) or not isinstance(value, list):
            return False
        f = _norm(fact_value)
        return any(isinstance(el, str) and _norm(el) in f for el in value)
    return False


def eval_cond(c, resolve):
    if "all" in c:
        return all(eval_cond(k, resolve) for k in c["all"])
    if "any" in c:
        return any(eval_cond(k, resolve) for k in c["any"])
    if "not" in c:
        return not eval_cond(c["not"], resolve)
    return eval_leaf(resolve(c["fact"]), c["op"], c.get("value"))


def facts_read(cond, out):
    if "all" in cond or "any" in cond:
        for k in cond.get("all", cond.get("any")):
            facts_read(k, out)
    elif "not" in cond:
        facts_read(cond["not"], out)
    else:
        f = cond.get("fact")
        if f in ECHO_FACTS and f not in out:
            out.append(f)


def run_rules(compiled, resolve):
    """Evaluate the live ruleset.

    Returns (decision, reason, matched_ids, freeze_any_decline, facts_names).
    Semantics: rules run by (priority, id); every matching rule is recorded in
    matched_rules; a matching stop-rule ends evaluation. The outcome is the one
    of the LAST matching rule (each match overrides the previous outcome).
    If none match, the ruleset default applies.
    """
    names = []
    if compiled is None:
        return None
    for r in compiled["rules"]:
        if r["enabled"]:
            facts_read(r["when"], names)
    decision = compiled["default"]["decision"]
    reason = compiled["default"]["reason"]
    matched, freeze_flags = [], []
    for r in compiled["rules"]:
        if not r["enabled"]:
            continue
        if eval_cond(r["when"], resolve):
            matched.append(r["id"])
            decision, reason = r["decision"], r["reason"]
            if r["decision"] == "DECLINE" and r.get("freeze"):
                freeze_flags.append(True)
            if r["stop"]:
                break
    return decision, reason, matched, bool(freeze_flags), names
