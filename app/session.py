"""Per-night state: sequencer (ordering, gaps, duplicates), ledger and decision pipeline.

Concurrency model: one asyncio event loop, one process. Each session has a single
drain task that processes events strictly in seq order; HTTP handlers only enqueue
their event and await a future. All state of a night lives in its Session object.
"""
import asyncio
import json
import logging
import time

from . import compiler
from .engine import run_rules
from .features import FactResolver, get_path
from .timeutil import parse_ts, hour_bucket
from .validation import MONEY_IN, MONEY_OUT

log = logging.getLogger("session")

REQUEST_BUDGET_S = 7.3          # we must answer within 8 s; keep a margin
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

SESSIONS = {}


def fingerprint(ev):
    """Duplicate identity: the payload without received_at (network-dependent)."""
    body = {k: v for k, v in ev.items() if k != "received_at"}
    return json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _fmt(v):
    return json.dumps(v, ensure_ascii=False)


class Pending:
    __slots__ = ("ev", "fp", "future", "deadline")

    def __init__(self, ev, fp, deadline):
        self.ev, self.fp, self.deadline = ev, fp, deadline
        self.future = asyncio.get_running_loop().create_future()


class Session:
    def __init__(self, sid, config):
        self.id = sid
        self.config = config
        self.gap_s = config["gap_timeout_ms"] / 1000.0
        self.hold_cap = config["hold_capacity_per_hour"]
        self.accounts = {a["account_id"]: {"ledger": a["balance"], "held": 0, "frozen": False,
                                           "customer": a["customer_id"]}
                         for a in config["accounts"]}
        rs = config["rules"]
        self.compiled = {"version": rs["version"], "default": rs["default"], "rules": []}
        self.history = []            # processed valid events, seq order
        self.by_seq = {}             # seq -> history record
        self.responses = {}          # seq -> (status, body, fp)
        self.given_up = set()
        self.pending = {}            # seq -> Pending
        self.next_seq = 1
        self.holds = {}              # seq -> {"account","amount","internal_to","open"}
        self.holds_by_hour = {}
        self.confirmed_fraud = set()
        self._draining = False
        self._gap_task = None
        self._gap_slot = None

    # ------------------------------------------------------------ sequencing
    def enqueue(self, ev, fp, deadline):
        """Returns ('cached', (status, body)) | ('error', (status, code)) | ('wait', future)."""
        seq = ev["seq"]
        if seq in self.responses:
            status, body, old_fp = self.responses[seq]
            if old_fp == fp:
                return "cached", (status, body)
            return "error", (409, "PAYLOAD_MISMATCH")
        if seq in self.pending:
            p = self.pending[seq]
            if p.fp == fp:
                return "wait", p.future
            return "error", (409, "PAYLOAD_MISMATCH")
        if seq in self.given_up or seq < self.next_seq:
            return "error", (409, "STALE_SEQ")
        p = Pending(ev, fp, deadline)
        self.pending[seq] = p
        if ev["type"] == "RULES_UPDATE":       # overlap the AI call with the wait
            compiler.prefetch(ev["rules"], max(0.5, deadline - time.monotonic()))
        self._kick()
        return "wait", p.future

    def _kick(self):
        if not self._draining:
            self._draining = True
            asyncio.ensure_future(self._drain())

    async def _drain(self):
        try:
            while self.next_seq in self.pending:
                seq = self.next_seq
                p = self.pending[seq]
                try:
                    status, body = await self._process(p)
                except Exception:              # never wedge the night
                    log.exception("processing failed for %s seq %s", self.id, seq)
                    status, body = 200, dict(ACK)
                self.responses[seq] = (status, body, p.fp)
                del self.pending[seq]
                self.next_seq = seq + 1
                if not p.future.done():
                    p.future.set_result((status, body))
        finally:
            self._draining = False
        if self.next_seq in self.pending:       # something arrived during the last await
            self._kick()
        elif self.pending:
            self._arm_gap_timer()

    def _arm_gap_timer(self):
        slot = self.next_seq
        if self._gap_task is not None and not self._gap_task.done() and self._gap_slot == slot:
            return
        self._gap_slot = slot
        self._gap_task = asyncio.ensure_future(self._gap_wait(slot))

    async def _gap_wait(self, slot):
        await asyncio.sleep(self.gap_s)
        if self.next_seq == slot and slot not in self.pending and self.pending:
            self._give_up_until(min(self.pending))

    def _give_up_until(self, upto):
        """Mark every missing slot below `upto` as lost and move on."""
        while self.next_seq < upto and self.next_seq not in self.pending:
            self.given_up.add(self.next_seq)
            self.next_seq += 1
        self._kick()

    def force_until(self, seq):
        """Request deadline nearly reached: stop waiting for anything before seq."""
        if self.next_seq < seq and self.next_seq not in self.pending:
            self._give_up_until(seq)

    # ------------------------------------------------------------ processing
    async def _process(self, p):
        ev = p.ev
        t = ev["type"]
        ts = parse_ts(ev["ts"])
        if t == "SESSION_START":
            return await self._compile(ev["config"]["rules"], p, ev, ts)
        if t == "RULES_UPDATE":
            return await self._compile(ev["rules"], p, ev, ts)
        if t == "ANALYST_VERDICT":
            self._verdict(ev)
            self._record(ev, ts)
            return 200, dict(ACK)
        if t in MONEY_IN:
            acc = self.accounts[ev["account_id"]]
            acc["ledger"] += ev["amount"]
            self._record(ev, ts)
            bal = acc["ledger"] - acc["held"]
            return 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [],
                         "actions": [], "balance_after": bal,
                         "explanation": f"APPROVE: incoming {t} of {ev['amount']} credited; no rules apply to money coming in."}
        if t in MONEY_OUT:
            body = self._money_out(ev, ts)
            self._record(ev, ts)
            return 200, body
        self._record(ev, ts)          # LOGIN, SIM_SWAP, SESSION_END, ...
        return 200, dict(ACK)

    def _record(self, ev, ts):
        rec = {"seq": ev["seq"], "type": ev["type"], "ts": ts, "ev": ev}
        self.history.append(rec)
        self.by_seq[ev["seq"]] = rec

    async def _compile(self, ruleset, p, ev, ts):
        budget = max(0.5, p.deadline - time.monotonic() - 0.2)
        try:
            compiled = await compiler.compile_ruleset(ruleset, budget)
        except Exception as e:      # noqa: BLE001
            log.warning("ruleset %s failed to compile: %r", ruleset.get("version"), e)
            self._record(ev, ts)
            return 422, {"error": "COMPILATION_FAILED"}
        self.compiled = compiled
        self._record(ev, ts)
        return 200, dict(ACK)

    def _verdict(self, ev):
        ref = ev["ref_seq"]
        if ref >= ev["seq"]:
            return
        hold = self.holds.get(ref)
        if hold and hold["open"]:
            acc = self.accounts[hold["account"]]
            acc["held"] -= hold["amount"]
            if ev["verdict"] == "LEGIT":
                acc["ledger"] -= hold["amount"]
                if hold["internal_to"]:
                    self.accounts[hold["internal_to"]]["ledger"] += hold["amount"]
            hold["open"] = False
        rec = self.by_seq.get(ref)
        if ev["verdict"] == "FRAUD" and rec and rec["type"] == "TRANSFER":
            payee = get_path(rec["ev"], "counterparty.account_id")
            if payee is not None:
                self.confirmed_fraud.add(payee)

    def _money_out(self, ev, ts):
        acc_id = ev["account_id"]
        acc = self.accounts[acc_id]
        amount = ev["amount"]
        available = acc["ledger"] - acc["held"]

        if acc["frozen"]:
            return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [],
                    "actions": [], "balance_after": available,
                    "explanation": f"DECLINE: account {acc_id} is frozen."}
        if available < amount:
            return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [],
                    "actions": [], "balance_after": available,
                    "explanation": f"DECLINE: available balance {available} is lower than the amount {amount}."}

        resolver = FactResolver(self, self.history, ev, ts, available)
        decision, reason, matched, freeze, names = run_rules(self.compiled, resolver.get)
        facts = {n: resolver.get(n) for n in names}
        reason_codes = [reason]
        rule_txt = ", ".join(matched) if matched else "default rule"

        if decision == "HOLD":
            b = hour_bucket(ts)
            if self.holds_by_hour.get(b, 0) >= self.hold_cap:
                decision, reason_codes = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.holds_by_hour[b] = self.holds_by_hour.get(b, 0) + 1

        actions = []
        if decision == "DECLINE" and freeze:
            actions = [{"type": "FREEZE", "account_id": acc_id}]
            acc["frozen"] = True

        internal_to = None
        if ev["type"] == "TRANSFER" and ev.get("rail") == "INTERNAL":
            internal_to = get_path(ev, "counterparty.account_id")
        if decision == "APPROVE":
            acc["ledger"] -= amount
            if internal_to in self.accounts:
                self.accounts[internal_to]["ledger"] += amount
        elif decision == "HOLD":
            acc["held"] += amount
            self.holds[ev["seq"]] = {"account": acc_id, "amount": amount,
                                     "internal_to": internal_to if internal_to in self.accounts else None,
                                     "open": True}

        fact_txt = ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())
        expl = f"{decision} by {rule_txt} ({', '.join(reason_codes)})"
        expl += f"; facts: {fact_txt}." if fact_txt else "."
        return {"decision": decision, "reason_codes": reason_codes, "matched_rules": matched,
                "actions": actions, "balance_after": acc["ledger"] - acc["held"],
                "facts": facts, "explanation": expl}
