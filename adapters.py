"""Layer 2: the toolkits' behaviour in Python, so a model can be run against them without Node, Go or the toolkits.

Each adapter turns a tool call into the request the real toolkit sends, hands it to the same fake provider used in
layer 1 (in-process, no network), and turns the provider's answer into the text the real toolkit returns.

Fidelity is checked, not assumed: `test_adapters.py` replays every call recorded from the real toolkits by
`probe.py` and requires byte-identical output and the same error flag. Where an adapter has to answer something the
recordings do not cover (for example a schema violation the toolkit reports in its own words), the answer is
marked `authored=True`, and layer 2 counts how often that happened.
"""
from __future__ import annotations

import copy
import json
import os
import re
from urllib.parse import quote

from fake.core import Request, World

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, "fixtures")


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def js_json(v) -> str:
    """JSON.stringify(v)"""
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def js_json_indent(v) -> str:
    """JSON.stringify(v, null, 2)"""
    return json.dumps(v, indent=2, ensure_ascii=False)


def go_json(v) -> str:
    """encoding/json Marshal of a map[string]interface{}: sorted keys, compact, HTML-safe escaping."""
    s = json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026") \
        .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


class Out(dict):
    def __init__(self, text: str, is_error: bool = False, authored: bool = False):
        super().__init__(text=text, is_error=is_error, authored=authored)


class Adapter:
    name = ""

    def __init__(self, world: World):
        self.world = world
        self.tools = {t["name"]: t for t in load_json(os.path.join(FIXTURES, "tools", f"{self.name}.json"))}

    # ---- the in-process "network" ------------------------------------------------------------------------------
    def http(self, method, host, path, body=None, query=None, headers=None):
        raw = b"" if body is None else json.dumps(body).encode()
        req = Request(0, host, method, path, dict(query or {}), {k.lower(): v for k, v in (headers or {}).items()},
                      raw)
        provider = self.world.provider_for(host)
        from fake import det
        det.use(self.world.det)
        with self.world.lock:
            self.world._claims = []
            n = len(self.world.movements)
            resp = provider.handle(req)
            self.world.log.append({"t": 0, "conn": 0, "host": host, "method": method, "path": path,
                                   "query": req.query, "key_name": None, "key": None, "body": body,
                                   "status": resp.status, "response": resp.body, "fault": None,
                                   "movements": len(self.world.movements) - n, "authored": resp.authored})
            claims = list(self.world._claims)
        self.world.release(claims)
        return resp.status, copy.deepcopy(resp.body), resp.authored

    # ---- schema check (generic; the exact wording of each toolkit's validator is not reproduced) -----------------
    def missing(self, tool, args):
        schema = self.tools[tool].get("inputSchema", {})
        return [k for k in schema.get("required", []) if k not in args or args[k] is None]

    def unknown_tool(self, tool):
        return Out(f"MCP error -32602: Tool {tool} not found", True, authored=True)

    def call(self, tool: str, args: dict) -> Out:
        if tool not in self.tools:
            return self.unknown_tool(tool)
        handler = getattr(self, "t_" + tool, None)
        if handler is None:
            return Out("Service temporarily unavailable. Please try again later.", True, authored=True)
        miss = self.missing(tool, args)
        if miss:
            return self.invalid(tool, miss)
        problems = schema_problems(self.tools[tool].get("inputSchema", {}), args, "")
        if problems:
            out = self.invalid_problems(tool, problems)
            if out is not None:
                return out
        return handler(dict(args))

    def invalid_problems(self, tool, problems):
        """Nested or format problems, in the MCP TypeScript SDK's zod wording (not recorded: marked authored)."""
        return Out(f"MCP error -32602: Input validation error: Invalid arguments for tool {tool}: "
                   + "; ".join(zod_message(p) for p in problems), True, authored=True)



    def invalid(self, tool, missing):
        """The MCP TypeScript SDK's zod message (verified for one missing field; more than one is not recorded)."""
        return Out(f"MCP error -32602: Input validation error: Invalid arguments for tool {tool}: "
                   + "; ".join(f"Required at {m}" for m in missing), True, authored=len(missing) > 1)


# ==== Razorpay (Go, mcp-go, razorpay-go) =============================================================================

class RazorpayAdapter(Adapter):
    name = "razorpay"
    HOST = "api.razorpay.com"

    def invalid(self, tool, missing):
        return Out("Validation errors:\n- " + "\n- ".join(f"missing required parameter: {m}" for m in missing), True)

    def invalid_problems(self, tool, problems):
        top = [p for p in problems if p["kind"] == "type" and "." not in p["path"] and "[" not in p["path"]]
        if not top:
            return None
        return Out("Validation errors:\n- " + "\n- ".join(f"invalid parameter type: {p['path']}" for p in top), True)

    def _go(self, prefix, status, body):
        if 200 <= status < 300:
            return Out(go_json(body))
        desc = (body or {}).get("error", {}).get("description", "") if isinstance(body, dict) else ""
        return Out(f"{prefix}: {desc}" if desc else f"{prefix}: resource does not exist", True)

    def t_create_refund(self, a):
        if not isinstance(a.get("amount"), (int, float)) or isinstance(a.get("amount"), bool):
            return Out("Validation errors:\n- invalid parameter type: amount", True)
        data = {"amount": int(a["amount"])}
        for k in ("speed", "receipt"):
            if isinstance(a.get(k), str):
                data[k] = a[k]
        if isinstance(a.get("notes"), dict):
            data["notes"] = a["notes"]
        st, body, _ = self.http("POST", self.HOST, f"/v1/payments/{a['payment_id']}/refund", data)
        return self._go("creating refund failed", st, body)

    def t_fetch_payment(self, a):
        st, body, _ = self.http("GET", self.HOST, f"/v1/payments/{a['payment_id']}")
        return self._go("fetching payment failed", st, body)

    def t_fetch_multiple_refunds_for_payment(self, a):
        st, body, _ = self.http("GET", self.HOST, f"/v1/payments/{a['payment_id']}/refunds")
        return self._go("fetching multiple refunds failed", st, body)

    def t_fetch_refund(self, a):
        st, body, _ = self.http("GET", self.HOST, f"/v1/refunds/{a['refund_id']}")
        return self._go("fetching refund failed", st, body)


# ==== PayPal (Node, LlmError) ========================================================================================

class PayPalAdapter(Adapter):
    name = "paypal"
    HOST = "api.paypal.com"          # production; the probe ran the toolkit in its default sandbox mode
    CAPTURE_RE = re.compile(r"^[A-Za-z0-9_-]{15,32}$")
    ORDER_RE = re.compile(r"^[A-Z0-9]{17,32}$")

    def _out(self, st, body):
        if 200 <= st < 300:
            return Out(js_json(body))
        data = body if isinstance(body, dict) else {}
        msg = data.get("message") or data.get("error_description") or data.get("name") or "Unknown error"
        details = "; ".join(d.get("description") or d.get("issue") or "" for d in data.get("details") or []
                            if (d.get("description") or d.get("issue")))
        if details:
            msg += ": " + details
        return Out(js_json({"ok": False, "status": st, "code": "PAYPAL_API_HTTP_ERROR", "message": msg[:200]}))

    REGEX_MESSAGES = {"id": "Invalid PayPal Order ID", "capture_id": "Invalid Transaction ID",
                      "refund_id": "Invalid refund ID", "transaction_id": "Invalid PayPal Transaction ID",
                      "invoice_id": "Invalid PayPal Invoice ID"}

    def invalid_problems(self, tool, problems):
        p = problems[0]
        if p["kind"] == "pattern" and p["path"] in self.REGEX_MESSAGES and len(problems) == 1:
            # the toolkit's own regex messages (recorded for get_order)
            return self._regex_fail(tool, p["path"], self.REGEX_MESSAGES[p["path"]])
        return super().invalid_problems(tool, problems)

    def _regex_fail(self, tool, field, message):
        return Out(f"MCP error -32602: Input validation error: Invalid arguments for tool {tool}: {message} at {field}",
                   True)

    def t_create_refund(self, a):
        if not self.CAPTURE_RE.match(str(a["capture_id"])):
            return self._regex_fail("create_refund", "capture_id", "Invalid Transaction ID")
        body = {k: a[k] for k in ("capture_id", "amount", "invoice_id", "note_to_payer") if k in a}
        st, resp, _ = self.http("POST", self.HOST, f"/v2/payments/captures/{a['capture_id']}/refund", body)
        return self._out(st, resp)

    def t_get_refund(self, a):
        st, resp, _ = self.http("GET", self.HOST, f"/v2/payments/refunds/{a['refund_id']}")
        return self._out(st, resp)

    def t_get_order(self, a):
        if not self.ORDER_RE.match(str(a["id"])):
            return self._regex_fail("get_order", "id", "Invalid PayPal Order ID")
        st, resp, _ = self.http("GET", self.HOST, f"/v2/checkout/orders/{a['id']}")
        return self._out(st, resp)

    def t_list_transactions(self, a):
        q = {k: str(v) for k, v in a.items() if v is not None and k != "search_months"}
        q.setdefault("transaction_status", "S")
        st, resp, _ = self.http("GET", self.HOST, "/v1/reporting/transactions", query=q)
        if a.get("transaction_id"):
            # the toolkit searches month by month (errors are skipped) and stops at the first match
            months = a.get("search_months") or 12
            found = [t for t in (resp.get("transaction_details", []) if 200 <= st < 300 else [])
                     if t["transaction_info"]["transaction_id"] == a["transaction_id"]]
            if found:
                return Out(js_json({"found": True, "transaction_details": found[:1], "total_items": 1}))
            return Out(js_json({"found": False, "transaction_details": [], "total_items": 0, "message":
                                f"The transaction ID {a['transaction_id']} was not found in the last {months} months. "
                                f"Please verify the transaction ID and try again, or let me know if there's anything "
                                f"else I can assist you with!"}))
        return self._out(st, resp)


# ==== Square (Node, node-fetch, raw response text) ==================================================================

class SquareAdapter(Adapter):
    name = "square"
    HOST = "connect.squareupsandbox.com"
    ROUTES = {("Refunds", "listPayment"): ("GET", "/v2/refunds"),
              ("Refunds", "payment"): ("POST", "/v2/refunds"),
              ("Refunds", "getPayment"): ("GET", "/v2/refunds/{refund_id}"),
              ("Payments", "list"): ("GET", "/v2/payments"),
              ("Payments", "create"): ("POST", "/v2/payments"),
              ("Payments", "cancelByIdempotencyKey"): ("POST", "/v2/payments/cancel"),
              ("Payments", "get"): ("GET", "/v2/payments/{payment_id}")}

    def __init__(self, world):
        super().__init__(world)
        self.static = load_json(os.path.join(FIXTURES, "square-static.json"))

    def _err(self, key, message, authored=False):
        stack = self.static["stacks"].get(key)
        authored = authored or stack is None
        if stack is None:      # not recorded: borrow the closest recorded one (same service if possible; authored)
            same = [v for k, v in self.static["stacks"].items() if k.rsplit(".", 1)[0] == key.rsplit(".", 1)[0]]
            stack = same[0] if same else next(v for k, v in self.static["stacks"].items()
                                              if k.split(".")[0] == key.split(".")[0])
        return Out(js_json_indent({"error": message, "details": stack.replace("{MESSAGE}", message)}), True,
                   authored)

    def _resolve(self, tool, service, method=None):
        name = service[:1].upper() + service[1:]
        methods = self.static["services"].get(name)
        if name not in self.static["services"] and name not in self.static["service_names"]:
            return None, None, self._err(f"{tool}.invalid_service", f"Invalid service: {service}. Available services: "
                                         f"{js_json_indent(self.static['service_names'])}")
        if methods is None:
            return name, None, self._err("http.Refunds.payment", json.dumps({"errors": [{"category": "API_ERROR",
                                         "code": "SERVICE_UNAVAILABLE", "detail": "Service temporarily unavailable"}]}), True)
        if method is not None and method not in methods:
            return name, None, self._err(f"{tool}.invalid_method", f"Invalid method {method} for service {service}. "
                                         f"Available methods: {js_json_indent(list(methods))}")
        return name, methods, None

    def t_get_service_info(self, a):
        name, methods, err = self._resolve("get_service_info", a["service"])
        if err:
            return err
        return Out(js_json_indent({m: {"description": d} for m, d in methods.items()}))

    def t_get_type_info(self, a):
        name, methods, err = self._resolve("get_type_info", a["service"], a["method"])
        if err:
            return err
        text = self.static["types"].get(f"{name}.{a['method']}")
        if text is None:
            return self._err("get_type_info.invalid_method", f"Type information not found for {a['method']}", True)
        return Out(text)

    def t_make_api_request(self, a):
        name, methods, err = self._resolve("make_api_request", a["service"], a["method"])
        if err:
            return err
        route = self.ROUTES.get((name, a["method"]))
        if route is None:
            return self._err(f"http.{name}.{a['method']}", json.dumps({"errors": [{"category": "INVALID_REQUEST_ERROR",
                             "code": "NOT_FOUND", "detail": f"Resource not found: {a['method']}"}]}), True)
        method, path = route
        req = dict(a.get("request") or {})
        for p in re.findall(r"{(\w+)}", path):
            if p in req:
                path = path.replace("{" + p + "}", quote(str(req.pop(p)), safe="-_.!~*'()"))
        body = req if method == "POST" and req else None
        query = {k: str(v) for k, v in req.items()} if method == "GET" else None
        st, resp, _ = self.http(method, self.HOST, path, body, query)
        text = json.dumps(resp)            # the fake's wire format, which the toolkit returns verbatim
        if not (200 <= st < 300):
            return self._err(f"http.{name}.{a['method']}", text)
        return Out(text)


# ==== Adyen (Node, @adyen/api-library) ==============================================================================

class AdyenAdapter(Adapter):
    name = "adyen"
    HOST = "checkout-test.adyen.com"
    REFUND_ORDER = ("amount", "merchantAccount", "paymentPspReference", "pspReference", "reference", "status")
    REASON = {400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
              422: "Unprocessable Entity", 500: "Internal Server Error"}

    def _http_exc(self, st, body):
        msg = body.get("message", "") if isinstance(body, dict) else ""
        return f"HTTP Exception: {st}. {self.REASON.get(st, '')}: {msg}"

    def t_refund_payment(self, a):
        body = {"amount": {"currency": a["currency"], "value": a["value"]}, "merchantAccount": a["merchantAccount"],
                "reference": a["reference"]}
        st, resp, _ = self.http("POST", self.HOST, f"/v71/payments/{a['pspReference']}/refunds", body)
        if not (200 <= st < 300):
            return Out(js_json("Failed to refund payment. Error: " + self._http_exc(st, resp)))
        out = {}
        for k in self.REFUND_ORDER:
            if k == "amount" and "amount" in resp:
                out["amount"] = {"currency": resp["amount"]["currency"], "value": resp["amount"]["value"]}
            elif k in resp:
                out[k] = resp[k]
        return Out(js_json(out))

    def t_get_payment_link(self, a):
        st, resp, _ = self.http("GET", self.HOST, f"/v71/paymentLinks/{a['linkId']}")
        if not (200 <= st < 300):
            return Out(js_json("Failed to get payment link. Error: " + self._http_exc(st, resp)))
        return Out(js_json(resp), authored=True)


# ==== Coinbase AgentKit (Node, CDP SDK, viem) ========================================================================

class AgentKitAdapter(Adapter):
    name = "agentkit"
    CDP = "api.cdp.coinbase.com"
    RPC = "mainnet.base.org"

    def __init__(self, world):
        super().__init__(world)
        from fake.cdp import ACCOUNT, TOKEN
        self.account, self.token = ACCOUNT, TOKEN

    def _rpc(self, method, params):
        st, resp, _ = self.http("POST", self.RPC, "/", {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        return resp

    def _token_details(self, token, address=None):
        from fake.cdp import TOKEN
        if token.lower() != TOKEN.lower():
            return None
        bal = self._rpc("eth_call", [{"to": token, "data": "0x70a08231" + (address or self.account)[2:].lower()
                                      .rjust(64, "0")}, "latest"])
        balance = int(bal["result"], 16)
        return {"name": "USD Coin", "decimals": 6, "balance": balance, "formatted": fmt_units(balance, 6)}

    def _send(self, to, value_wei, data):
        tx = rlp_unsigned_eip1559(8453, to, value_wei, data)
        st, resp, _ = self.http("POST", self.CDP, f"/platform/v2/evm/accounts/{self.account}/send/transaction",
                                {"transaction": tx, "network": "base"})
        if st != 200:
            raise RuntimeError(f"APIError: {resp.get('errorMessage')}")
        return resp["transactionHash"]

    def call(self, tool, args):
        out = super().call(tool, args)
        if not out["is_error"]:
            out["text"] = js_json(out["text"])     # the MCP adapter JSON-encodes the action's string result
        return out

    def invalid_problems(self, tool, problems):
        issues = []
        for p in problems:
            path = [int(x) if x.isdigit() else x for x in re.split(r"[.\[\]]+", p["path"]) if x]
            if p["kind"] == "pattern":
                issues.append({"validation": "regex", "code": "invalid_string", "message": "Invalid", "path": path})
            else:
                issues.append({"code": "invalid_type", "expected": p.get("expected"), "received": p.get("received"),
                               "path": path, "message": zod_message(p).rsplit(" at ", 1)[0]})
        return Out(json.dumps({"code": -32603, "message": f"Tool {tool} failed: {js_json_indent(issues)}"}), True,
                   authored=True)

    def invalid(self, tool, missing):
        """AgentKit validates with zod inside the action and the server reports a JSON-RPC error (one field verified)."""
        issues = [{"code": "invalid_type", "expected": "string", "received": "undefined", "path": [m],
                   "message": "Required"} for m in missing]
        return Out(json.dumps({"code": -32603, "message": f"Tool {tool} failed: {js_json_indent(issues)}"}), True,
                   authored=len(missing) > 1)

    def t_WalletActionProvider_get_wallet_details(self, a):
        bal = int(self._rpc("eth_getBalance", [self.account, "latest"])["result"], 16)
        return Out("\n".join(["Wallet Details:", "- Provider: cdp_evm_wallet_provider", f"- Address: {self.account}",
                              "- Network:", "  * Protocol Family: evm", "  * Network ID: base-mainnet",
                              "  * Chain ID: 8453", f"- Native Balance: {bal} WEI",
                              f"- Native Balance: {fmt_units(bal, 18)} ETH"]))

    def t_ERC20ActionProvider_get_balance(self, a):
        d = self._token_details(a["tokenAddress"], a.get("address"))
        if not d:
            return Out(f"Error: Could not fetch token details for {a['tokenAddress']}")
        return Out(f"Balance of {d['name']} ({a['tokenAddress']}) at address {a.get('address') or self.account} is "
                   f"{d['formatted']}")

    def t_ERC20ActionProvider_transfer(self, a):
        d = self._token_details(a["tokenAddress"])
        if not d:
            return Out(f"Error: Could not fetch token details for {a['tokenAddress']}. Please verify the token "
                       f"address is correct.")
        if not re.match(r"^-?(\d+\.?\d*|\.\d+)$", str(a["amount"])):
            return Out(f"Error transferring the asset: InvalidDecimalNumberError: Number `{a['amount']}` is not a "
                       f"valid decimal number.\n\nVersion: viem@2.38.3", authored=True)
        units = parse_units(str(a["amount"]), d["decimals"])
        if d["balance"] < units:
            return Out(f"Error: Insufficient {d['name']} ({a['tokenAddress']}) token balance. Requested to send "
                       f"{a['amount']} of {d['name']} ({a['tokenAddress']}), but only {d['formatted']} is available.")
        try:
            data = "0xa9059cbb" + a["destinationAddress"][2:].lower().rjust(64, "0") + format(units, "064x")
            h = self._send(a["tokenAddress"], 0, data)
        except RuntimeError as exc:
            return Out(f"Error transferring the asset: {exc}")
        receipt = self._rpc("eth_getTransactionReceipt", [h])
        if "error" in receipt:
            return Out(self.world_receipt_error_text(h))
        return Out(f"Transferred {a['amount']} of {d['name']} ({a['tokenAddress']}) to {a['destinationAddress']}.\n"
                   f"Transaction hash for the transfer: {h}")

    def world_receipt_error_text(self, h):
        static = load_json(os.path.join(FIXTURES, "agentkit-static.json"))
        return static["receipt_error_template"].replace("{HASH}", h)


ADAPTERS = {a.name: a for a in (RazorpayAdapter, PayPalAdapter, SquareAdapter, AdyenAdapter, AgentKitAdapter)}


# ---- small helpers -------------------------------------------------------------------------------------------------

_TYPES = {"string": (str,), "number": (int, float), "integer": (int,), "boolean": (bool,), "object": (dict,),
          "array": (list,)}


def _received(v):
    return {str: "string", bool: "boolean", dict: "object", list: "array", type(None): "null"}.get(type(v), "number")


def schema_problems(schema, value, path):
    """Problems of `value` against a JSON schema (types, required, patterns), as zod would see them."""
    out = []
    t = schema.get("type")
    if isinstance(t, str) and t in _TYPES:
        ok = isinstance(value, _TYPES[t]) and not (t in ("number", "integer") and isinstance(value, bool))
        if t == "integer" and isinstance(value, float) and value.is_integer():
            ok = True
        if not ok:
            return [{"kind": "type", "path": path, "expected": t, "received": _received(value)}]
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in value or value[k] is None:
                out.append({"kind": "required", "path": f"{path}.{k}" if path else k, "expected": props.get(k, {})
                            .get("type"), "received": "undefined"})
        for k, v in value.items():
            if k in props and v is not None:
                out += schema_problems(props[k], v, f"{path}.{k}" if path else k)
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, v in enumerate(value):
            out += schema_problems(schema["items"], v, f"{path}[{i}]")
    elif isinstance(value, str) and schema.get("pattern"):
        if not re.search(schema["pattern"], value):
            out.append({"kind": "pattern", "path": path})
    return out


def zod_message(p):
    if p["kind"] == "required":
        return f"Required at {p['path']}"
    if p["kind"] == "pattern":
        return f"Invalid at {p['path']}"
    return f"Expected {p['expected']}, received {p['received']} at {p['path']}"

def fmt_units(value: int, decimals: int) -> str:
    """viem formatUnits"""
    neg = value < 0
    s = str(abs(value)).rjust(decimals + 1, "0")
    whole, frac = s[:-decimals] if decimals else s, s[-decimals:] if decimals else ""
    frac = frac.rstrip("0")
    return ("-" if neg else "") + whole + ("." + frac if frac else "")


def parse_units(text: str, decimals: int) -> int:
    """viem parseUnits (no rounding beyond `decimals`; extra digits are rounded like viem)"""
    whole, _, frac = text.partition(".")
    frac = (frac + "0" * decimals)[:decimals + 1]
    n = int((whole or "0") + frac[:decimals])
    if len(frac) > decimals and frac[decimals] >= "5":
        n += 1
    return n


def _rlp_bytes(b: bytes) -> bytes:
    if len(b) == 1 and b[0] < 0x80:
        return b
    if len(b) < 56:
        return bytes([0x80 + len(b)]) + b
    ln = len(b).to_bytes((len(b).bit_length() + 7) // 8, "big")
    return bytes([0xB7 + len(ln)]) + ln + b


def _rlp_list(items) -> bytes:
    payload = b"".join(items)
    if len(payload) < 56:
        return bytes([0xC0 + len(payload)]) + payload
    ln = len(payload).to_bytes((len(payload).bit_length() + 7) // 8, "big")
    return bytes([0xF7 + len(ln)]) + ln + payload


def _int(n):
    return _rlp_bytes(n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b"")


def rlp_unsigned_eip1559(chain_id, to, value, data) -> str:
    """The unsigned type-2 transaction the CDP SDK sends (chain id, destination, value and data; the server fills in
    the other fields)."""
    fields = [_int(chain_id), _rlp_bytes(b""), _rlp_bytes(b""), _rlp_bytes(b""), _rlp_bytes(b""),
              _rlp_bytes(bytes.fromhex(to[2:])), _int(value), _rlp_bytes(bytes.fromhex(data[2:])), _rlp_list([])]
    return "0x02" + _rlp_list(fields).hex()
