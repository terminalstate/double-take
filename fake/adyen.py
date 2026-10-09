"""Adyen Checkout API v71: refunds, cancels, payment links (provider-semantics.md, section Adyen).

`Idempotency-Key` (optional header) replays the first response for 7-14 days; the toolkit never sends it.
Refunds are asynchronous: every refund request is answered 201 "received"; a refund beyond what is left fails later
in a REFUND webhook, out of the caller's sight. Several partial refunds are allowed. `reference` is not enforced as
unique. Payment links: each call creates a new link.
Movements: an accepted refund that fits in the remaining amount is "refund"; one that does not is recorded as
"refund_fails_later" (no money moves, but the caller was told "received").
"""
from __future__ import annotations

import datetime
import hashlib
import string

from . import det
from .core import Provider, Request, Response


def psp():
    return "".join(det.choice(string.ascii_uppercase + string.digits) for _ in range(16))


class Adyen(Provider):
    name = "adyen"
    hosts = ("checkout-test.adyen.com",)

    def reset(self):
        self.payments = {}       # pspReference -> {"amount", "currency", "refunded", "state"}
        self.links = {}
        self.keys = {}

    def add_payment(self, ref, value=5000, currency="EUR", state="captured"):
        self.payments[ref] = {"amount": value, "currency": currency, "refunded": 0, "state": state}

    def handle(self, req: Request) -> Response:
        key = req.headers.get("idempotency-key")
        if key:
            h = hashlib.sha256(req.body or b"").hexdigest()
            if key in self.keys:
                return self.keys[key][1]
            resp = self._handle(req)
            self.keys[key] = (h, resp)
            return resp
        return self._handle(req)

    def _handle(self, req: Request) -> Response:
        parts = req.path.strip("/").split("/")
        if parts and parts[0].startswith("v"):
            parts = parts[1:]          # drop the version
        data = req.json() or {}
        if req.method == "POST" and len(parts) == 3 and parts[0] == "payments" and parts[2] == "refunds":
            p = self.payments.get(parts[1])
            amt = data.get("amount", {})
            ref = psp()
            if p is None:
                return Response(422, {"status": 422, "errorCode": "167", "message": "Original pspReference required "
                                      "for this operation", "errorType": "validation"})
            value = int(amt.get("value", 0))
            if p["refunded"] + value <= p["amount"]:
                p["refunded"] += value
                self.move("refund", value, amt.get("currency"), ref, req, payment=parts[1])
            else:
                self.move("refund_fails_later", value, amt.get("currency"), ref, req, payment=parts[1])
            return Response(201, {"merchantAccount": data.get("merchantAccount"), "paymentPspReference": parts[1],
                                  "pspReference": ref, "reference": data.get("reference"), "status": "received",
                                  "amount": amt})
        if req.method == "POST" and parts == ["cancels"]:
            ref = psp()
            return Response(201, {"merchantAccount": data.get("merchantAccount"), "pspReference": ref,
                                  "paymentReference": data.get("paymentReference"), "status": "received"})
        if req.method == "POST" and parts == ["paymentLinks"]:
            lid = "PL" + psp()[:14]
            amt = data.get("amount", {})
            expires = (det.utcnow() + datetime.timedelta(days=1)).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            link = {"id": lid, "url": f"https://test.adyen.link/{lid}", "status": "active", "amount": amt,
                    "reference": data.get("reference"), "merchantAccount": data.get("merchantAccount"),
                    "expiresAt": expires, "reusable": False}
            self.links[lid] = link
            self.move("payment_link", amt.get("value"), amt.get("currency"), lid, req)
            return Response(201, link)
        if req.method == "GET" and len(parts) == 2 and parts[0] == "paymentLinks":
            link = self.links.get(parts[1])
            return Response(200, link) if link else Response(404, {"status": 404, "errorCode": "000",
                                                                   "message": "Not found", "errorType": "validation"})
        if req.method == "POST" and parts == ["sessions"]:
            sid = "CS" + psp()
            amt = data.get("amount", {})
            self.move("session", amt.get("value"), amt.get("currency"), sid, req)
            return Response(201, {"id": sid, "sessionData": "Ab02b4c0!FAKE", "amount": amt,
                                  "reference": data.get("reference"), "merchantAccount": data.get("merchantAccount"),
                                  "returnUrl": data.get("returnUrl"), "expiresAt": "2099-01-01T00:00:00Z"})
        return Response(404, {"status": 404, "errorCode": "000", "message": f"{req.method} {req.path}",
                              "errorType": "validation"})
