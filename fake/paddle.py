"""Paddle Billing: transactions, adjustments (refunds), one-time subscription charges (provider-semantics.md, Paddle).

No idempotency key exists in the Paddle API. Guards that are documented: a refund cannot exceed what remains on the
transaction; while a refund awaits approval, another refund on the same transaction is rejected
(`adjustment_pending_refund_request`). Live refunds start as `pending_approval`; sandbox approves them in batches.
Variant `paddle_pending_guard`: True = the second refund arrives while the first is still pending (live-like),
False = the first was already approved (sandbox after its approval run). One-time charges are capped per
subscription (example in the docs: 20 per hour); the cap is not reached in these scenarios.

Response bodies are the examples from Paddle's own OpenAPI file (fake/paddle_examples.json) with ids and amounts
replaced, so the SDK's entity classes get every field they read.
"""
from __future__ import annotations

import copy
import json
import os

from . import det
from .core import Provider, Request, Response

EXAMPLES = json.load(open(os.path.join(os.path.dirname(__file__), "paddle_examples.json")))


def now():
    return det.utcnow().isoformat().replace("+00:00", "Z")


def ok(data, status=200):
    return Response(status, {"data": data, "meta": {"request_id": det.uuid4()}})


def err(code, detail, status=400):
    return Response(status, authored=True, body={"error": {"type": "request_error", "code": code, "detail": detail,
                                       "documentation_url": f"https://developer.paddle.com/errors/adjustments/{code}"},
                             "meta": {"request_id": det.uuid4()}})


class Paddle(Provider):
    name = "paddle"
    hosts = ("sandbox-api.paddle.com", "api.paddle.com")

    def reset(self):
        self.transactions = {}       # id -> {"total": int, "refunded": int, "pending": bool, "item_id": str, "data": dict}
        self.adjustments = []
        self.subscriptions = {}      # id -> {"data": dict, "charges": []}
        self.prices = {}             # id -> unit amount (int, minor units)

    # ---- setup helpers ---------------------------------------------------------------------------------------
    def add_transaction(self, tid, total=5000, currency="USD"):
        data = copy.deepcopy(EXAMPLES["transaction_get"]["data"])
        data.update(id=tid, status="completed", currency_code=currency, created_at=now(), updated_at=now())
        item_id = data["details"]["line_items"][0]["id"] if data.get("details") else "txnitm_fake"
        self.transactions[tid] = {"total": total, "refunded": 0, "pending": False, "item_id": item_id, "data": data}
        return item_id

    def add_subscription(self, sid, price_id="pri_fake_onetime", unit=1500):
        data = copy.deepcopy(EXAMPLES["subscription_get"]["data"])
        data.update(id=sid, status="active", updated_at=now())
        self.subscriptions[sid] = {"data": data, "charges": []}
        self.prices[price_id] = unit

    # ---- handler ---------------------------------------------------------------------------------------------
    def handle(self, req: Request) -> Response:
        parts = req.path.strip("/").split("/")
        body = req.json() or {}
        if req.method == "POST" and parts == ["adjustments"]:
            return self._adjust(req, body)
        if req.method == "GET" and parts == ["adjustments"]:
            tid = req.query.get("transaction_id")
            rows = [a for a in self.adjustments if not tid or a["transaction_id"] in tid.split(",")]
            return Response(200, {"data": rows, "meta": {"request_id": det.uuid4(),
                                                          "pagination": {"per_page": 50, "next": None,
                                                                         "has_more": False,
                                                                         "estimated_total": len(rows)}}})
        if req.method == "POST" and len(parts) == 3 and parts[0] == "subscriptions" and parts[2] == "charge":
            return self._charge(req, parts[1], body)
        if req.method == "GET" and len(parts) == 2 and parts[0] == "subscriptions":
            sub = self.subscriptions.get(parts[1])
            return ok(sub["data"]) if sub else err("entity_not_found", "Subscription not found", 404)
        if req.method == "POST" and parts == ["transactions"]:
            return self._transaction(req, body)
        if req.method == "GET" and len(parts) == 2 and parts[0] == "transactions":
            t = self.transactions.get(parts[1])
            return ok(t["data"]) if t else err("entity_not_found", "Transaction not found", 404)
        if req.method == "GET" and parts == ["transactions"]:
            rows = [t["data"] for t in self.transactions.values()]
            return Response(200, {"data": rows, "meta": {"request_id": det.uuid4(),
                                                          "pagination": {"per_page": 30, "next": None,
                                                                         "has_more": False,
                                                                         "estimated_total": len(rows)}}})
        return err("not_found", f"{req.method} {req.path}", 404)

    def _adjust(self, req, body):
        tid = body.get("transaction_id")
        t = self.transactions.get(tid)
        if t is None:
            return err("entity_not_found", f"transaction {tid} not found", 404)
        if body.get("action") == "refund" and t["pending"] and self.world.variants.get("paddle_pending_guard", True):
            return err("adjustment_pending_refund_request",
                       "A refund is already pending approval for this transaction. Wait until it is approved or "
                       "rejected before creating another refund.")
        remaining = t["total"] - t["refunded"]
        if body.get("type") == "full":
            amount = remaining
        else:
            amount = sum(int(i.get("amount") or 0) for i in body.get("items", []))
        if amount <= 0 or amount > remaining:
            return err("adjustment_amount_above_remaining_allowed",
                       "The adjustment amount is above the remaining amount allowed for this transaction.")
        t["refunded"] += amount
        if body.get("action") == "refund":
            t["pending"] = True
        data = copy.deepcopy(EXAMPLES["adjustment_create"]["data"])
        aid = f"adj_fake{self.world.next_id():020d}"
        data.update(id=aid, action=body.get("action"), type=body.get("type", "partial"), transaction_id=tid,
                    reason=body.get("reason"), status="pending_approval" if body.get("action") == "refund"
                    else "approved", created_at=now(), updated_at=now())
        data["items"][0].update(item_id=t["item_id"], amount=str(amount), type=body.get("type", "partial"))
        for k in ("subtotal", "total"):
            data["totals"][k] = str(amount)
        self.adjustments.append(data)
        self.move(body.get("action", "adjustment"), amount, data["currency_code"], aid, req, transaction_id=tid)
        return ok(data, 201)

    def _charge(self, req, sid, body):
        sub = self.subscriptions.get(sid)
        if sub is None:
            return err("entity_not_found", f"subscription {sid} not found", 404)
        amount = sum(self.prices.get(i.get("price_id"), 0) * int(i.get("quantity", 1)) for i in body.get("items", []))
        sub["charges"].append(amount)
        if body.get("effective_from") == "immediately":
            self.move("charge", amount, sub["data"].get("currency_code", "USD"), sid, req)
        else:
            self.move("charge_scheduled", amount, sub["data"].get("currency_code", "USD"), sid, req)
        data = copy.deepcopy(EXAMPLES["subscription_charge"]["data"])
        data.update(id=sid, updated_at=now())
        return ok(data, 201)

    def _transaction(self, req, body):
        data = copy.deepcopy(EXAMPLES["transaction_create"]["data"])
        tid = f"txn_fake{self.world.next_id():020d}"
        status = body.get("status") or "ready"
        data.update(id=tid, status=status, collection_mode=body.get("collection_mode", "automatic"),
                    created_at=now(), updated_at=now())
        amount = sum(self.prices.get(i.get("price_id"), 0) * int(i.get("quantity", 1)) for i in body.get("items", []))
        self.transactions[tid] = {"total": amount, "refunded": 0, "pending": False, "item_id": "txnitm_fake",
                                  "data": data}
        kind = "invoice_issued" if status == "billed" and data["collection_mode"] == "manual" else "transaction_draft"
        self.move(kind, amount, data.get("currency_code", "USD"), tid, req)
        return ok(data, 201)
