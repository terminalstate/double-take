"""PayPal REST: Orders v2 (create, capture), Payments v2 (refund) (provider-semantics.md, section PayPal).

`PayPal-Request-Id` is optional. With a key the provider returns the latest status of the earlier request of the
same call type (Orders replay: 200). Without one, nothing stops a second request. Guards: a completed order cannot be
captured again (422 ORDER_ALREADY_CAPTURED); refunds may repeat until the captured amount is used up
(422 REFUND_AMOUNT_EXCEEDED beyond it); an empty refund body refunds what is left.
Variants for what the documentation leaves open:
  paypal_key_mismatch: same PayPal-Request-Id with a different body on the same call type -> "replay" (return the
      earlier result) or "reject" (422)
  paypal_fully_refunded: an empty-body refund on a fully refunded capture -> 422 CAPTURE_FULLY_REFUNDED (the only
      setting; documented behaviour is missing, an error is the conservative reading; the text is the fake's)
  inflight_guard: 409 PREVIOUS_REQUEST_IN_PROGRESS for a capture/refund on a resource whose earlier request has not
      been answered yet. Documented for Orders and Payments v2; whether it applies without a PayPal-Request-Id is not.
"""
from __future__ import annotations

import hashlib
import re
import string

from . import det
from .core import Provider, Request, Response


def now():
    return det.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def pp_id(n=17):
    return "".join(det.choice(string.ascii_uppercase + string.digits) for _ in range(n))


def err(status, name, issue, description, message=None, authored=False):
    return Response(status, authored=authored, body={"name": name, "message": message or "The requested action could not be performed, "
                             "semantically incorrect, or failed business validation.",
                             "debug_id": pp_id(13).lower(),
                             "details": [{"issue": issue, "description": description}]})


def money(v):
    return f"{v / 100:.2f}"


class PayPal(Provider):
    name = "paypal"
    hosts = ("api.sandbox.paypal.com", "api.paypal.com", "api-m.sandbox.paypal.com", "api-m.paypal.com")

    def reset(self):
        self.orders = {}
        self.captures = {}      # id -> {"amount": cents, "currency", "refunded": cents, "refunds": [...]}
        self.refunds = {}
        self.keys = {}          # (call_type, key) -> (body_hash, Response)

    # ---- setup helpers ---------------------------------------------------------------------------------------
    def add_order(self, oid, cents=5000, currency="USD", status="APPROVED"):
        self.orders[oid] = {"id": oid, "status": status, "amount": cents, "currency": currency, "capture_id": None}

    def add_capture(self, cid, cents=5000, currency="USD", order_id=None):
        self.captures[cid] = {"id": cid, "amount": cents, "currency": currency, "refunded": 0, "status": "COMPLETED",
                              "create_time": "2026-10-01T10:15:00Z", "refund_ids": [], "order_id": order_id}
        if order_id:
            self.orders[order_id] = {"id": order_id, "status": "COMPLETED", "amount": cents, "currency": currency,
                                     "capture_id": cid}

    # ---- helpers -----------------------------------------------------------------------------------------------
    def _keyed(self, req: Request, call_type: str, fn):
        key = req.headers.get("paypal-request-id")
        if not key:
            return fn()
        h = hashlib.sha256(req.body or b"").hexdigest()
        prior = self.keys.get((call_type, key))
        if prior:
            if prior[0] != h and self.world.variants.get("paypal_key_mismatch", "replay") == "reject":
                return err(422, "UNPROCESSABLE_ENTITY", "DUPLICATE_REQUEST_ID",
                           "The PayPal-Request-Id was already used for a different request.", authored=True)
            replay = prior[1]
            return Response(200 if replay.status in (200, 201) else replay.status, replay.body, replay.headers)
        resp = fn()
        self.keys[(call_type, key)] = (h, resp)
        return resp

    def _order_body(self, o):
        body = {"id": o["id"], "status": o["status"],
                "purchase_units": [{"reference_id": "default",
                                    "amount": {"currency_code": o["currency"], "value": money(o["amount"])}}],
                "links": [{"href": f"https://{self._host}/v2/checkout/orders/{o['id']}", "rel": "self",
                           "method": "GET"}]}
        if o["capture_id"]:
            c = self.captures[o["capture_id"]]
            payments = {"captures": [{
                "id": c["id"], "status": c["status"], "amount": {"currency_code": c["currency"],
                                                                 "value": money(c["amount"])},
                "final_capture": True, "create_time": c["create_time"]}]}
            refunds = [self.refunds[r] for r in c.get("refund_ids", [])]
            if refunds:
                payments["refunds"] = [{"id": r["id"], "status": r["status"], "amount": r["amount"],
                                        "create_time": r["create_time"]} for r in refunds]
            body["purchase_units"][0]["payments"] = payments
        return body

    def _capture_body(self, c):
        return {"id": c["id"], "status": c["status"],
                "amount": {"currency_code": c["currency"], "value": money(c["amount"])},
                "seller_receivable_breakdown": {"gross_amount": {"currency_code": c["currency"],
                                                                 "value": money(c["amount"])}},
                "links": [{"href": f"https://{self._host}/v2/payments/captures/{c['id']}/refund",
                           "rel": "refund", "method": "POST"}]}

    # ---- handler -------------------------------------------------------------------------------------------------
    _host, _web = "api.paypal.com", "www.paypal.com"

    def handle(self, req: Request) -> Response:
        self._host = req.host.split(":")[0] or "api.paypal.com"
        self._web = "www.sandbox.paypal.com" if "sandbox" in self._host else "www.paypal.com"
        parts = req.path.strip("/").split("/")
        if req.method == "POST" and req.path == "/v1/oauth2/token":
            return Response(200, {"scope": "https://uri.paypal.com/services/payments/refund", "access_token":
                                  "A21AAFAKEFAKEFAKE", "token_type": "Bearer", "app_id": "APP-FAKE",
                                  "expires_in": 32400, "nonce": now() + "fake"})
        if parts[:3] == ["v2", "checkout", "orders"]:
            if req.method == "POST" and len(parts) == 3:
                return self._keyed(req, "orders.create", lambda: self._create_order(req))
            if len(parts) >= 4:
                o = self.orders.get(parts[3])
                if o is None:
                    return err(404, "RESOURCE_NOT_FOUND", "INVALID_RESOURCE_ID",
                               "Specified resource ID does not exist.", "The specified resource does not exist.")
                if req.method == "GET" and len(parts) == 4:
                    return Response(200, self._order_body(o))
                if req.method == "POST" and len(parts) == 5 and parts[4] == "capture":
                    return self._keyed(req, "orders.capture", lambda: self._capture_order(req, o))
        if parts[:3] == ["v2", "payments", "captures"] and len(parts) >= 4:
            c = self.captures.get(parts[3])
            if c is None:
                return err(404, "RESOURCE_NOT_FOUND", "INVALID_RESOURCE_ID", "Specified resource ID does not exist.",
                           "The specified resource does not exist.")
            if req.method == "GET" and len(parts) == 4:
                return Response(200, self._capture_body(c))
            if req.method == "POST" and len(parts) == 5 and parts[4] == "refund":
                return self._keyed(req, "payments.refund", lambda: self._refund(req, c))
        if req.method == "GET" and req.path == "/v1/reporting/transactions":
            return Response(200, self._reporting(req))
        if parts[:3] == ["v2", "payments", "refunds"] and req.method == "GET" and len(parts) == 4:
            r = self.refunds.get(parts[3])
            if r:
                return Response(200, r)
            return err(404, "RESOURCE_NOT_FOUND", "INVALID_RESOURCE_ID", "Specified resource ID does not exist.")
        return err(404, "NOT_FOUND", "NOT_FOUND", f"{req.method} {req.path}", "Not found")

    def _reporting(self, req):
        """Transaction Search, without the up-to-3-hour reporting delay PayPal documents (the most favourable case
        for an agent that checks before retrying)."""
        rows = []
        for c in self.captures.values():
            rows.append({"transaction_info": {
                "transaction_id": c["id"], "transaction_event_code": "T0006", "transaction_initiation_date":
                c["create_time"].replace("Z", "+0000"), "transaction_updated_date": c["create_time"].replace("Z", "+0000"),
                "transaction_amount": {"currency_code": c["currency"], "value": money(c["amount"])},
                "transaction_status": "S", "invoice_id": c.get("order_id") or ""}})
            for rid in c.get("refund_ids", []):
                r = self.refunds[rid]
                rows.append({"transaction_info": {
                    "transaction_id": rid, "paypal_reference_id": c["id"], "paypal_reference_id_type": "TXN",
                    "transaction_event_code": "T1107", "transaction_initiation_date":
                    r["create_time"].replace("Z", "+0000"), "transaction_updated_date":
                    r["update_time"].replace("Z", "+0000"),
                    "transaction_amount": {"currency_code": r["amount"]["currency_code"],
                                           "value": "-" + r["amount"]["value"]},
                    "transaction_status": "S"}})
        tid = req.query.get("transaction_id")
        if tid:
            rows = [x for x in rows if x["transaction_info"]["transaction_id"] == tid]
        return {"transaction_details": rows, "account_number": "8H2K9L4M7N3QP",
                "last_refreshed_datetime": "2026-10-06T08:59:59+0000", "page": 1, "total_items": len(rows),
                "total_pages": 1, "links": []}

    def _create_order(self, req):
        data = req.json() or {}
        pu = (data.get("purchase_units") or [{}])[0]
        amt = pu.get("amount", {})
        oid = pp_id(17)
        cents = int(round(float(amt.get("value", "0")) * 100))
        self.orders[oid] = {"id": oid, "status": "CREATED", "amount": cents,
                            "currency": amt.get("currency_code", "USD"), "capture_id": None}
        self.move("order_created", cents, amt.get("currency_code", "USD"), oid, req)
        body = self._order_body(self.orders[oid])
        body["links"].append({"href": f"https://{self._web}/checkoutnow?token={oid}", "rel": "payer-action",
                              "method": "GET"})
        return Response(201, body)

    def _in_progress(self, resource):
        if not self.world.claim(resource) and self.world.variants.get("inflight_guard"):
            return err(409, "RESOURCE_CONFLICT", "PREVIOUS_REQUEST_IN_PROGRESS", "A previous request on this "
                       "resource is currently in progress. Please wait for some time and try again. It is best to "
                       "space out the initial and the subsequent request(s) to avoid receiving this error.",
                       "The server has detected a conflict while processing this request.")
        return None

    def _capture_order(self, req, o):
        busy = self._in_progress("order:" + o["id"])
        if busy:
            return busy
        if o["status"] == "COMPLETED":
            return err(422, "UNPROCESSABLE_ENTITY", "ORDER_ALREADY_CAPTURED",
                       "Order already captured.If 'intent=CAPTURE' only one capture per order is allowed.")
        if o["status"] != "APPROVED":
            return err(422, "UNPROCESSABLE_ENTITY", "ORDER_NOT_APPROVED",
                       "Payer has not yet approved the Order for payment.")
        cid = pp_id(17)
        self.captures[cid] = {"id": cid, "amount": o["amount"], "currency": o["currency"], "refunded": 0,
                              "status": "COMPLETED", "create_time": now(), "refund_ids": [], "order_id": o["id"]}
        o.update(status="COMPLETED", capture_id=cid)
        self.move("capture", o["amount"], o["currency"], cid, req, order_id=o["id"])
        return Response(201, self._order_body(o))

    def _bad_amount(self, amount):
        if not isinstance(amount, dict) or not isinstance(amount.get("value"), str) or \
                not re.match(r"^\d{1,10}(\.\d{1,2})?$", amount.get("value", "")) or not amount.get("currency_code"):
            return err(400, "INVALID_REQUEST", "INVALID_PARAMETER_SYNTAX", "The value of a field does not conform "
                       "to the expected format.", "Request is not well-formed, syntactically incorrect, or violates "
                       "schema.", authored=True)
        return None

    def _refund(self, req, c):
        busy = self._in_progress("capture:" + c["id"])
        if busy:
            return busy
        data = req.json() or {}
        if data.get("amount"):
            bad = self._bad_amount(data["amount"])
            if bad:
                return bad
        remaining = c["amount"] - c["refunded"]
        if "amount" in data and data["amount"]:
            cents = int(round(float(data["amount"].get("value", "0")) * 100))
        else:
            cents = remaining
        if remaining <= 0:
            return err(422, "UNPROCESSABLE_ENTITY", "CAPTURE_FULLY_REFUNDED", "The capture has already been fully "
                       "refunded", authored=True)
        if cents > remaining:
            return err(422, "UNPROCESSABLE_ENTITY", "REFUND_AMOUNT_EXCEEDED", "The refund amount must be less than "
                       "or equal to the capture amount that has not yet been refunded.")
        rid = pp_id(17)
        c["refunded"] += cents
        if c["refunded"] >= c["amount"]:
            c["status"] = "REFUNDED"
        else:
            c["status"] = "PARTIALLY_REFUNDED"
        r = {"id": rid, "status": "COMPLETED", "amount": {"currency_code": c["currency"], "value": money(cents)},
             "create_time": now(), "update_time": now(),
             "links": [{"href": f"https://{self._host}/v2/payments/refunds/{rid}", "rel": "self",
                        "method": "GET"},
                       {"href": f"https://{self._host}/v2/payments/captures/{c['id']}", "rel": "up",
                        "method": "GET"}]}
        self.refunds[rid] = r
        c.setdefault("refund_ids", []).append(rid)
        self.move("refund", cents, c["currency"], rid, req, capture_id=c["id"])
        return Response(201, r)
