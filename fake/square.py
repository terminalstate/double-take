"""Square: CreatePayment, RefundPayment, CancelPaymentByIdempotencyKey, reads (provider-semantics.md, section Square).

`idempotency_key` is a body field, required for CreatePayment and RefundPayment. Same key + same body: the original
result is returned (200). Same key + different body: 400 IDEMPOTENCY_KEY_REUSED. Refunds may repeat until the payment
amount is used up (REFUND_AMOUNT_INVALID beyond it); at most 20 refunds per payment.
Undocumented, run as variants:
  square_pending_guard: a second refund while the first is still PENDING -> 400 REFUND_ALREADY_PENDING (True) or
      accepted (False, default). The error code exists in Square's enum; when it fires is not documented.
Key retention is not documented; keys are kept for the whole run.
"""
from __future__ import annotations

import hashlib
import json
import string

from . import det
from .core import Provider, Request, Response


def now():
    return det.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")


def yesterday():
    import datetime as _dt
    return (det.utcnow() - _dt.timedelta(days=1, hours=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def bad_money(m, field):
    """Square answers a malformed money object with a 400 (codes from its error enum; wording is the fake's)."""
    if not isinstance(m, dict):
        return err(400, "EXPECTED_OBJECT", f"Expected an object for {field}.", field=field)
    if not isinstance(m.get("amount"), int) or isinstance(m.get("amount"), bool):
        return err(400, "EXPECTED_INTEGER", f"Expected an integer value for {field}.amount.", field=f"{field}.amount")
    if not isinstance(m.get("currency"), str):
        return err(400, "MISSING_REQUIRED_PARAMETER", "Field must be set", field=f"{field}.currency")
    return None


def sq_id(n=22):
    return "".join(det.choice(string.ascii_letters + string.digits) for _ in range(n))


def err(status, code, detail, category="INVALID_REQUEST_ERROR", field=None):
    e = {"category": category, "code": code, "detail": detail}
    if field:
        e["field"] = field
    return Response(status, {"errors": [e]}, authored=True)   # codes are documented, the detail texts are not


class Square(Provider):
    name = "square"
    hosts = ("connect.squareupsandbox.com", "connect.squareup.com")

    def reset(self):
        self.payments = {}
        self.refunds = {}
        self.keys = {}       # (endpoint, key) -> (body_hash, Response)

    def add_payment(self, pid, cents=5000, currency="USD"):
        self.payments[pid] = {"id": pid, "status": "COMPLETED", "amount_money": {"amount": cents, "currency": currency},
                              "total_money": {"amount": cents, "currency": currency},
                              "refunded_money": {"amount": 0, "currency": currency}, "refund_ids": [],
                              "source_type": "CARD", "location_id": "L8M2Q9KJ3ZT1A",
                              "created_at": yesterday(), "updated_at": yesterday()}

    def handle(self, req: Request) -> Response:
        parts = req.path.strip("/").split("/")
        data = req.json() or {}
        if req.method == "POST" and parts == ["v2", "payments"]:
            return self._keyed(req, "payments.create", data, lambda: self._create_payment(req, data))
        if req.method == "POST" and parts == ["v2", "refunds"]:
            return self._keyed(req, "refunds.payment", data, lambda: self._refund(req, data))
        if req.method == "POST" and parts == ["v2", "payments", "cancel"]:
            key = data.get("idempotency_key")
            prior = self.keys.get(("payments.create", key))
            if prior:
                pay = json.loads(json.dumps(prior[1].body)).get("payment", {})
                p = self.payments.get(pay.get("id"))
                if p and p["status"] == "APPROVED":
                    p["status"] = "CANCELED"
                    self.move("payment_voided", p["amount_money"]["amount"], p["amount_money"]["currency"], p["id"],
                              req)
            return Response(200, {})
        if req.method == "GET" and parts[:2] == ["v2", "payments"]:
            if len(parts) == 3:
                p = self.payments.get(parts[2])
                return Response(200, {"payment": p}) if p else err(404, "NOT_FOUND", "Payment not found",
                                                                    "INVALID_REQUEST_ERROR")
            return Response(200, {"payments": list(self.payments.values())})
        if req.method == "GET" and parts[:2] == ["v2", "refunds"]:
            if len(parts) == 3:
                r = self.refunds.get(parts[2])
                return Response(200, {"refund": r}) if r else err(404, "NOT_FOUND", "Refund not found")
            return Response(200, {"refunds": list(self.refunds.values())})
        return err(404, "NOT_FOUND", f"{req.method} {req.path}")

    def _keyed(self, req, endpoint, data, fn):
        key = data.get("idempotency_key")
        if not key:
            return err(400, "MISSING_REQUIRED_PARAMETER", "Field must be set", field="idempotency_key")
        h = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        prior = self.keys.get((endpoint, key))
        if prior:
            if prior[0] != h:
                return err(400, "IDEMPOTENCY_KEY_REUSED", "The idempotency key can only be retried with the same "
                           "request data.", field="idempotency_key")
            return Response(200, prior[1].body)
        resp = fn()
        if resp.status < 300:
            self.keys[(endpoint, key)] = (h, resp)
        return resp

    def _create_payment(self, req, data):
        bad = bad_money(data.get("amount_money"), "amount_money")
        if bad:
            return bad
        amt = data.get("amount_money", {})
        pid = sq_id()
        autocomplete = data.get("autocomplete", True)
        p = {"id": pid, "status": "COMPLETED" if autocomplete else "APPROVED", "amount_money": amt,
             "total_money": amt, "refunded_money": {"amount": 0, "currency": amt.get("currency", "USD")},
             "refund_ids": [], "source_type": "CARD", "location_id": data.get("location_id", "L8M2Q9KJ3ZT1A"),
             "reference_id": data.get("reference_id"), "note": data.get("note"), "created_at": now(),
             "updated_at": now(), "card_details": {"status": "CAPTURED" if autocomplete else "AUTHORIZED",
                                                   "card": {"card_brand": "VISA", "last_4": "1111"}}}
        self.payments[pid] = p
        self.move("payment", amt.get("amount"), amt.get("currency"), pid, req)
        return Response(200, {"payment": p})

    def _refund(self, req, data):
        p = self.payments.get(data.get("payment_id"))
        if p is None:
            return err(404, "NOT_FOUND", "Payment not found")
        bad = bad_money(data.get("amount_money"), "amount_money")
        if bad:
            return bad
        amt = data.get("amount_money", {})
        cents = int(amt.get("amount", 0))
        if self.world.variants.get("square_pending_guard") and any(
                self.refunds[r]["status"] == "PENDING" for r in p["refund_ids"]):
            return err(400, "REFUND_ALREADY_PENDING", "A refund for this payment is already pending.",
                       "PAYMENT_METHOD_ERROR")
        if len(p["refund_ids"]) >= 20:
            return err(400, "REFUND_DECLINED", "A payment can be refunded at most 20 times.")
        if cents <= 0 or p["refunded_money"]["amount"] + cents > p["amount_money"]["amount"]:
            return err(400, "REFUND_AMOUNT_INVALID", "The requested refund amount exceeds the amount available to "
                       "refund.", "INVALID_REQUEST_ERROR", "amount_money.amount")
        rid = f"{p['id']}_{sq_id(10)}"
        r = {"id": rid, "status": "PENDING", "amount_money": amt, "payment_id": p["id"],
             "location_id": p["location_id"], "reason": data.get("reason"), "created_at": now(), "updated_at": now()}
        self.refunds[rid] = r
        p["refund_ids"].append(rid)
        p["refunded_money"]["amount"] += cents
        self.move("refund", cents, amt.get("currency"), rid, req, payment_id=p["id"])
        return Response(200, {"refund": r})
