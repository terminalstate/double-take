"""Razorpay payments API: capture, refunds, instant settlements (provider-semantics.md, section Razorpay).

No idempotency header outside RazorpayX payouts. Refund `receipt` is unique per payment when given (400 on reuse).
Guards: refunds may repeat until the captured amount is used up; over-refund and "already fully refunded" are rejected
synchronously. Variants for what the documentation leaves open:
  razorpay_capture_error: which of the two documented errors a second capture gets ("already_paid" | "not_authorized")
  razorpay_settlement_dedupe: whether a second identical instant settlement is rejected as a duplicate (window unknown)
  inflight_guard: the documented 400 "another payment operation is in progress" for a capture/refund that arrives
      while an earlier one on the same payment has not been answered yet (and "another payout operation for
      merchant is in progress" for instant settlements). Documented; how long an operation counts as in progress is
      not, so it is a variant: True = until the fake answers the earlier request.
"""
from __future__ import annotations


from . import det
from .core import Provider, Request, Response


def err(desc, code="BAD_REQUEST_ERROR", status=400, reason="input_validation_failed"):
    return Response(status, {"error": {"code": code, "description": desc, "source": "business",
                                       "step": "payment_initiation", "reason": reason, "metadata": {}}})


class Razorpay(Provider):
    name = "razorpay"
    hosts = ("api.razorpay.com",)

    def reset(self):
        self.payments = {}
        self.refunds = {}
        self.settlements = []
        self.balance = 10_000_000

    def add_payment(self, pid, amount, status="captured", currency="INR"):
        self.payments[pid] = {"id": pid, "entity": "payment", "amount": amount, "currency": currency,
                              "status": status, "captured": status == "captured", "amount_refunded": 0,
                              "refund_status": None, "method": "card", "order_id": "order_" + pid[4:],
                              "created_at": int(det.now()) - 3600}

    def _refund_obj(self, rid):
        return self.refunds[rid]

    def handle(self, req: Request) -> Response:
        parts = req.path.strip("/").split("/")
        data = req.json() or {}
        if parts[:2] != ["v1", "payments"] and parts[:2] != ["v1", "refunds"] and parts[:2] != ["v1", "settlements"]:
            return err(f"The requested URL was not found on the server. {req.path}", status=404)
        # ---- payments --------------------------------------------------------------------------------------
        if parts[:2] == ["v1", "payments"] and len(parts) >= 3:
            pay = self.payments.get(parts[2])
            if pay is None:
                return err("The id provided does not exist")
            if req.method == "GET" and len(parts) == 3:
                return Response(200, {k: v for k, v in pay.items() if not k.startswith("_")})
            if req.method == "GET" and len(parts) == 4 and parts[3] == "refunds":
                items = [r for r in self.refunds.values() if r["payment_id"] == pay["id"]]
                return Response(200, {"entity": "collection", "count": len(items), "items": items})
            if req.method == "POST" and len(parts) == 4 and parts[3] in ("capture", "refund"):
                if not self.world.claim("payment:" + pay["id"]) and self.world.variants.get("inflight_guard"):
                    return err("Request failed because another payment operation is in progress.")
            if req.method == "POST" and len(parts) == 4 and parts[3] == "capture":
                if pay["status"] != "authorized":
                    if self.world.variants.get("razorpay_capture_error", "already_paid") == "already_paid":
                        return err("Your payment has been declined as the order is already paid. Please initiate "
                                   "the payment with a new order.")
                    return err("Payment is not in authorized state.")
                if int(data.get("amount", -1)) != pay["amount"]:
                    return err("Capture amount must be equal to the amount authorized.")
                pay.update(status="captured", captured=True)
                self.move("capture", pay["amount"], pay["currency"], pay["id"], req)
                return Response(200, {k: v for k, v in pay.items() if not k.startswith("_")})
            if req.method == "POST" and len(parts) == 4 and parts[3] == "refund":
                if pay["status"] not in ("captured", "refunded"):
                    return err("The payment has not been captured yet.")
                receipt = data.get("receipt")
                if receipt and any(r["payment_id"] == pay["id"] and r.get("receipt") == receipt
                                   for r in self.refunds.values()):
                    return err("Duplicate receipt found for this refund request.")
                if pay["amount_refunded"] >= pay["amount"]:
                    return err("The payment has been fully refunded already.")
                amount = int(data.get("amount", pay["amount"] - pay["amount_refunded"]))
                if amount + pay["amount_refunded"] > pay["amount"]:
                    return err("The refund amount provided is greater than amount captured.")
                rid = f"rfnd_{self.world.next_id():014d}"
                self.refunds[rid] = {"id": rid, "entity": "refund", "amount": amount, "currency": pay["currency"],
                                     "payment_id": pay["id"], "receipt": receipt, "notes": data.get("notes", {}),
                                     "status": "processed", "speed_requested": data.get("speed", "normal"),
                                     "speed_processed": "normal", "created_at": int(det.now())}
                pay["amount_refunded"] += amount
                pay["refund_status"] = "full" if pay["amount_refunded"] >= pay["amount"] else "partial"
                if pay["amount_refunded"] >= pay["amount"]:
                    pay["status"] = "refunded"
                self.move("refund", amount, pay["currency"], rid, req, payment_id=pay["id"])
                return Response(200, self.refunds[rid])
            return err("The requested URL was not found on the server.", status=404)
        # ---- refunds ----------------------------------------------------------------------------------------
        if parts[:2] == ["v1", "refunds"] and req.method == "GET":
            if len(parts) == 3:
                r = self.refunds.get(parts[2])
                return Response(200, r) if r else err("The id provided does not exist")
            items = list(self.refunds.values())
            return Response(200, {"entity": "collection", "count": len(items), "items": items})
        # ---- instant settlements ----------------------------------------------------------------------------
        if parts[:3] == ["v1", "settlements", "ondemand"]:
            if req.method == "POST" and len(parts) == 3:
                if not self.world.claim("settlements") and self.world.variants.get("inflight_guard"):
                    return err("Another payout operation for merchant is in progress. Please try again later.")
                amount = int(data.get("amount") or 0)
                if data.get("settle_full_balance"):
                    amount = self.balance
                if self.world.variants.get("razorpay_settlement_dedupe") and any(
                        s["amount_requested"] == amount and s.get("description") == data.get("description")
                        for s in self.settlements):
                    return err("Duplicate ondemand settlement request.")
                if amount > self.balance:
                    return err("Amount requested for the ondemand settlement exceeds the settlement balance.")
                self.balance -= amount
                sid = f"setlod_{self.world.next_id():012d}"
                s = {"id": sid, "entity": "settlement.ondemand", "amount_requested": amount, "amount_settled": 0,
                     "amount_pending": amount, "amount_reversed": 0, "fees": 0, "tax": 0, "currency": "INR",
                     "settle_full_balance": bool(data.get("settle_full_balance")), "status": "initiated",
                     "description": data.get("description"), "notes": data.get("notes", {}),
                     "created_at": int(det.now())}
                self.settlements.append(s)
                self.move("settlement", amount, "INR", sid, req)
                return Response(200, s)
            if req.method == "GET" and len(parts) == 3:
                return Response(200, {"entity": "collection", "count": len(self.settlements),
                                      "items": self.settlements})
            if req.method == "GET" and len(parts) == 4:
                for s in self.settlements:
                    if s["id"] == parts[3]:
                        return Response(200, s)
                return err("The id provided does not exist")
        return err(f"The requested URL was not found on the server. {req.method} {req.path}", status=404)
