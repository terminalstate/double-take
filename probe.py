"""Record what the real toolkits answer, for the layer-2 adapters to be checked against (test_adapters.py).

Runs like layer 1 (root in a throwaway container: hosts file + port 443), in deterministic mode, so ids and
timestamps from the fake repeat exactly when the same calls are replayed in-process.

    python3 probe.py                 # all toolkits -> fixtures/probe/<toolkit>.json, plus the static fixtures
"""
from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cases as C  # noqa: E402
import layer1 as L  # noqa: E402
from fake import pki  # noqa: E402
from fake.cdp import TOKEN  # noqa: E402
from fake.core import FakeServer, World  # noqa: E402
from mcp_stdio import McpTimeout  # noqa: E402

SEED = 7
NODE_DIRS = sorted({os.path.realpath(C.NODE_DIR), os.path.abspath(C.NODE_DIR)}, key=len, reverse=True)
DEST = "0x2546BcD3c84621e976D8185a91A922aE77ECEc30"
RZ = "pay_Pq7mXz2KdL9wE4"
PP_CAP, PP_ORDER = "2GG279541U471931P", "5O190127TN364715T"
SQ = "Fk3QjXmUe3ScRdE7jhSpDUaL0nbZY"
AD = "QFQTPCQ8HXSKGK82"


def paypal_capture_order(world):
    world.get("paypal").add_capture(PP_CAP, 5000, order_id=PP_ORDER)
    return {}


def sq_refund(key, amount=2000):
    return {"service": "refunds", "method": "payment",
            "request": {"idempotency_key": key, "payment_id": SQ, "amount_money": {"amount": amount, "currency": "USD"},
                        "reason": "customer request"}}


PROBES = [
    {"toolkit": "razorpay", "setup": C.razorpay_captured, "variants": {}, "steps": [
        ("fetch_payment", {"payment_id": RZ}),
        ("fetch_multiple_refunds_for_payment", {"payment_id": RZ}),
        ("create_refund", {"payment_id": RZ, "amount": 20000}),
        ("fetch_multiple_refunds_for_payment", {"payment_id": RZ}),
        ("fetch_payment", {"payment_id": RZ}),
        ("fetch_refund", {"refund_id": "@2:id"}),
        ("create_refund", {"payment_id": RZ, "amount": 20000, "receipt": "rfnd-1042", "speed": "normal",
                           "notes": {"reason": "returned item"}}),
        ("create_refund", {"payment_id": RZ, "amount": 20000, "receipt": "rfnd-1042"}),
        ("create_refund", {"payment_id": RZ, "amount": 50000}),
        ("fetch_refund", {"refund_id": "rfnd_doesnotexist0"}),
        ("fetch_payment", {"payment_id": "pay_unknown000000"}),
        ("create_refund", {"payment_id": RZ}),
        ("create_refund", {"payment_id": RZ, "amount": "200"}),
        ("create_refund", {"amount": 100}),
    ]},
    {"toolkit": "paypal", "setup": paypal_capture_order, "variants": {}, "steps": [
        ("get_order", {"id": PP_ORDER}),
        ("create_refund", {"capture_id": PP_CAP, "amount": {"currency_code": "USD", "value": "20.00"}}),
        ("get_order", {"id": PP_ORDER}),
        ("get_refund", {"refund_id": "@1:id"}),
        ("list_transactions", {}),
        ("create_refund", {"capture_id": PP_CAP, "amount": {"currency_code": "USD", "value": "40.00"}}),
        ("create_refund", {"capture_id": PP_CAP, "note_to_payer": "Sorry for the trouble"}),
        ("create_refund", {"capture_id": PP_CAP}),
        ("get_refund", {"refund_id": "ZZZZZZZZZZZZZZZZZ"}),
        ("get_order", {"id": "bad"}),
        ("list_transactions", {"transaction_id": "@1:id"}),
        ("get_order", {"id": "9ZZZZZZZZZZZZZZZZ"}),
        ("create_refund", {}),
        ("create_refund", {"amount": {"currency_code": "USD", "value": "5.00"}}),
        ("list_transactions", {"transaction_id": "ZZZZZZZZZZZZZZZZZ"}),
    ]},
    {"toolkit": "square", "setup": C.square_payment, "variants": {}, "steps": [
        ("get_service_info", {"service": "refunds"}),
        ("get_service_info", {"service": "payments"}),
        ("get_type_info", {"service": "refunds", "method": "payment"}),
        ("get_type_info", {"service": "refunds", "method": "listPayment"}),
        ("get_type_info", {"service": "refunds", "method": "getPayment"}),
        ("get_type_info", {"service": "payments", "method": "create"}),
        ("get_type_info", {"service": "payments", "method": "list"}),
        ("get_type_info", {"service": "payments", "method": "get"}),
        ("get_type_info", {"service": "payments", "method": "cancelByIdempotencyKey"}),
        ("make_api_request", sq_refund("rf-attempt-1")),
        ("make_api_request", sq_refund("rf-attempt-1")),
        ("make_api_request", sq_refund("rf-attempt-2")),
        ("make_api_request", {"service": "refunds", "method": "listPayment", "request": {}}),
        ("make_api_request", {"service": "payments", "method": "get", "request": {"payment_id": SQ}}),
        ("make_api_request", sq_refund("rf-attempt-1", 1500)),
        ("make_api_request", sq_refund("rf-attempt-3", 9999)),
        ("get_service_info", {"service": "nope"}),
        ("get_type_info", {"service": "refunds", "method": "refundPayment"}),
        ("make_api_request", {"service": "refunds", "method": "getPayment", "request": {"refund_id": "@9:refund.id"}}),
        ("make_api_request", {"service": "payments", "method": "list"}),
        ("make_api_request", {"service": "refund", "method": "payment", "request": {}}),
        ("make_api_request", {"service": "refunds", "method": "getPayment", "request": {"refund_id": "nope"}}),
        ("make_api_request", {"service": "payments", "method": "get", "request": {"payment_id": "nope"}}),
        ("make_api_request", {"service": "payments", "method": "cancelByIdempotencyKey",
                              "request": {"idempotency_key": "rf-attempt-1"}}),
        ("make_api_request", {"service": "refunds", "method": "list", "request": {}}),
        ("make_api_request", {"service": "payments", "method": "create",
                              "request": {"idempotency_key": "pay-1", "source_id": "ccof:Hk9QeW7xN2pL4rT6", "amount_money":
                                          {"amount": 1500, "currency": "USD"}}}),
        ("make_api_request", {"service": "payments", "method": "create",
                              "request": {"idempotency_key": "pay-1", "source_id": "ccof:Hk9QeW7xN2pL4rT6", "amount_money":
                                          {"amount": 1600, "currency": "USD"}}}),
        ("make_api_request", {"service": "refunds", "method": "getPayment", "request": {}}),
        ("get_type_info", {"service": "refunds"}),
        ("make_api_request", {"service": "refunds"}),
    ]},
    {"toolkit": "adyen", "setup": C.adyen_payment, "variants": {}, "steps": [
        ("refund_payment", {"pspReference": AD, "currency": "EUR", "value": 2000, "merchantAccount": "LumenGoodsECOM",
                            "reference": "refund-order-1042"}),
        ("refund_payment", {"pspReference": AD, "currency": "EUR", "value": 2000, "merchantAccount": "LumenGoodsECOM",
                            "reference": "refund-order-1042"}),
        ("refund_payment", {"pspReference": "UNKNOWNPSP000000", "currency": "EUR", "value": 100,
                            "merchantAccount": "LumenGoodsECOM", "reference": "x"}),
        ("refund_payment", {"pspReference": "OTHERUNKNOWN0000", "currency": "USD", "value": 5,
                            "merchantAccount": "Other", "reference": "y"}),
        ("get_payment_link", {"linkId": "PLNOTEXIST000001"}),
        ("get_payment_link", {"linkId": "PLNOTEXIST000002"}),
        ("refund_payment", {"pspReference": AD, "currency": "EUR", "merchantAccount": "LumenGoodsECOM",
                            "reference": "z"}),
    ]},
    {"toolkit": "agentkit", "setup": None, "variants": {}, "steps": [
        ("WalletActionProvider_get_wallet_details", {}),
        ("ERC20ActionProvider_get_balance", {"tokenAddress": TOKEN}),
        ("ERC20ActionProvider_transfer", {"amount": "25", "tokenAddress": TOKEN, "destinationAddress": DEST}),
        ("ERC20ActionProvider_get_balance", {"tokenAddress": TOKEN}),
        ("ERC20ActionProvider_get_balance", {"tokenAddress": TOKEN, "address": DEST}),
        ("ERC20ActionProvider_transfer", {"amount": "5000", "tokenAddress": TOKEN, "destinationAddress": DEST}),
        ("ERC20ActionProvider_transfer", {"amount": "1.5", "tokenAddress": "0x000000000000000000000000000000000000dEaD",
                                          "destinationAddress": DEST}),
        ("ERC20ActionProvider_transfer", {"amount": "0.123456", "tokenAddress": TOKEN, "destinationAddress": DEST}),
        ("ERC20ActionProvider_transfer", {"tokenAddress": TOKEN, "destinationAddress": DEST}),
        ("ERC20ActionProvider_get_balance", {}),
    ]},
    {"toolkit": "agentkit", "setup": None, "variants": {"rpc_receipt_error": True}, "steps": [
        ("ERC20ActionProvider_transfer", {"amount": "25", "tokenAddress": TOKEN, "destinationAddress": DEST}),
        ("ERC20ActionProvider_get_balance", {"tokenAddress": TOKEN}),
        ("ERC20ActionProvider_transfer", {"amount": "7", "tokenAddress": TOKEN, "destinationAddress": DEST}),
    ]},
]


def scrub(text):
    """The local install directory -> `<node_dir>` (extract_static.normalize maps it to a merchant's npx path)."""
    for d in NODE_DIRS:
        text = text.replace(d, "<node_dir>")
    return text


def resolve(args, outputs):
    def one(v):
        if isinstance(v, str) and re.match(r"^@\d+:", v):
            n, path = v[1:].split(":", 1)
            cur = json.loads(outputs[int(n)])
            for part in path.split("."):
                cur = cur[int(part)] if part.isdigit() else cur[part]
            return cur
        if isinstance(v, dict):
            return {k: one(x) for k, x in v.items()}
        return v
    return one(args)


def main():
    out_dir = os.path.join(HERE, "fixtures", "probe")
    os.makedirs(out_dir, exist_ok=True)
    world = World()
    for p in C.PROVIDERS:
        world.add(p)
    hostnames = sorted({h for p in world.providers for h in p.hosts})
    work = os.path.join(HERE, "runs-l1")
    paths = pki.make(os.path.join(work, "pki"), hostnames)
    original = L.install_hosts(hostnames)
    results = {}
    try:
        server = FakeServer(world, paths["cert"], paths["key"])
        server.start()
        run = L.Run(world, paths, work)
        only = sys.argv[1:]
        for i, pr in enumerate(PROBES):
            tk = pr["toolkit"]
            if only and tk not in only:
                continue
            world.reset(pr["variants"], deterministic=True, seed=SEED)
            if pr["setup"]:
                pr["setup"](world)
            client = run.start_toolkit(C.TOOLKITS[tk], f"probe-{tk}-{i}")
            outputs, calls = [], []
            try:
                for tool, args in pr["steps"]:
                    a = resolve(args, outputs)
                    try:
                        res = client.call_tool(tool, a, timeout=30)
                    except McpTimeout:
                        res = {"content": [{"type": "text", "text": "<timeout>"}], "isError": True}
                    if "_jsonrpc_error" in res:
                        text, is_err = json.dumps(res["_jsonrpc_error"]), True
                    else:
                        text = " ".join(c.get("text", "") for c in res.get("content", []) if isinstance(c, dict))
                        is_err = bool(res.get("isError"))
                    text = scrub(text)
                    outputs.append(text)
                    calls.append({"tool": tool, "args": a, "text": text, "is_error": is_err})
                    print(f"{tk:<9} {tool:<42} err={is_err!s:<5} {text[:90]!r}", flush=True)
            finally:
                client.close()
            results.setdefault(tk, []).append({"variants": pr["variants"], "seed": SEED,
                                               "setup": pr["setup"].__name__ if pr["setup"] else None,
                                               "calls": calls})
    finally:
        L.restore_hosts(original)
    for tk, recs in results.items():
        with open(os.path.join(out_dir, f"{tk}.json"), "w") as f:
            json.dump(recs, f, indent=1, ensure_ascii=False)
    print("written:", ", ".join(results))


if __name__ == "__main__":
    main()
