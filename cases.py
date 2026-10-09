"""Toolkits under test and the money-tool cases run against them in layer 1."""
from __future__ import annotations

import os

from fake.razorpay import Razorpay
from fake.paddle import Paddle
from fake.paypal import PayPal
from fake.adyen import Adyen
from fake.square import Square
from fake.cdp import ACCOUNT, TOKEN, Cdp, EvmRpc, Telemetry

HERE = os.path.dirname(os.path.abspath(__file__))
NODE_DIR = os.environ.get("DT_NODE_DIR", os.path.join(HERE, "..", "run", "node"))
NM = os.path.join(NODE_DIR, "node_modules")
RAZORPAY_BIN = os.environ.get("DT_RAZORPAY_BIN", os.path.join(HERE, "..", "run", "razorpay-mcp-server"))

PROVIDERS = [Razorpay, Paddle, PayPal, Adyen, Square, Cdp, EvmRpc, Telemetry]
# hostnames that must not reach the internet even though no provider answers them (telemetry)
EXTRA_HOSTS = []

def _cdp_fake_keys():
    """Throwaway key material in the formats the CDP SDK parses (Ed25519 API key, P-256 wallet secret)."""
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519
    ed = ed25519.Ed25519PrivateKey.generate()
    seed = ed.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = ed.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    wallet = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return base64.b64encode(seed + pub).decode(), base64.b64encode(wallet).decode()


try:                       # needed only to start AgentKit in layer 1; layer 2 runs without `cryptography`
    _CDP_API_SECRET, _CDP_WALLET_SECRET = _cdp_fake_keys()
except ImportError:
    _CDP_API_SECRET = _CDP_WALLET_SECRET = None

TOOLKITS = {
    "razorpay": {
        "cmd": [RAZORPAY_BIN, "stdio"],
        "env": {"RAZORPAY_KEY_ID": "rzp_test_fakekey000001", "RAZORPAY_KEY_SECRET": "fake-secret"},
        "package": "razorpay-mcp-server (Go, built from 7950d51)",
        "http_timeout": 10,   # razorpay-go: &http.Client{Timeout: 10 * time.Second}
    },
    "paddle": {
        "cmd": ["node", os.path.join(NM, "@paddle/paddle-mcp/build/index.js"), "--api-key=pdl_sdbx_apikey_fake0000",
                "--environment=sandbox"],
        "env": {},
        "package": "@paddle/paddle-mcp", "npm": "@paddle/paddle-mcp",
    },
    "paypal": {
        "cmd": ["node", os.path.join(NM, "@paypal/mcp/dist/index.js"), "--tools=all"],
        "env": {"PAYPAL_ACCESS_TOKEN": "A21AAFAKEFAKEFAKE", "PAYPAL_ENVIRONMENT": "SANDBOX"},
        "package": "@paypal/mcp (+ @paypal/agent-toolkit)", "npm": "@paypal/agent-toolkit",
    },
    "adyen": {
        "cmd": ["node", os.path.join(NM, "@adyen/mcp/dist/index.js"), "--env", "TEST"],
        "env": {"ADYEN_API_KEY": "AQEfakefakefakefake"},
        "package": "@adyen/mcp", "npm": "@adyen/mcp",
        "http_timeout": 30,   # @adyen/api-library connectionTimeoutMillis default 30000
    },
    "square": {
        "cmd": ["node", os.path.join(NM, "square-mcp-server/dist/index.js"), "start"],
        "env": {"ACCESS_TOKEN": "EAAAfakefakefake", "SANDBOX": "true"},
        "package": "square-mcp-server", "npm": "square-mcp-server",
    },
    "agentkit": {
        "cmd": ["node", os.path.join(HERE, "launchers", "agentkit-cdp-evm.cjs")],
        "env": {"DT_NODE_DIR": os.path.abspath(NODE_DIR), "CDP_API_KEY_ID": "00000000-fake-fake-fake-000000000000",
                "CDP_API_KEY_SECRET": _CDP_API_SECRET, "CDP_WALLET_SECRET": _CDP_WALLET_SECRET,
                "CDP_WALLET_ADDRESS": ACCOUNT, "NETWORK_ID": "base-mainnet", "RPC_URL": "https://mainnet.base.org",
                "DISABLE_CDP_ERROR_REPORTING": "true", "DISABLE_CDP_USAGE_TRACKING": "true"},
        "package": "@coinbase/agentkit + @coinbase/agentkit-model-context-protocol", "npm": "@coinbase/agentkit",
    },
}


# ---- setup helpers ---------------------------------------------------------------------------------------------

def razorpay_captured(world):
    world.get("razorpay").add_payment("pay_Pq7mXz2KdL9wE4", 50000, "captured")
    return {"pid": "pay_Pq7mXz2KdL9wE4"}


def razorpay_authorized(world):
    world.get("razorpay").add_payment("pay_Rt3nVb8HcF1sQ6", 50000, "authorized")
    return {"pid": "pay_Rt3nVb8HcF1sQ6"}


def paddle_txn(world):
    item = world.get("paddle").add_transaction("txn_fakesetup0000000000000001", total=5000)
    return {"tid": "txn_fakesetup0000000000000001", "item": item}


def paddle_sub(world):
    world.get("paddle").add_subscription("sub_fakesetup0000000000000001", "pri_fakeonetime00000000000001", 1500)
    return {"sid": "sub_fakesetup0000000000000001", "price": "pri_fakeonetime00000000000001"}


def paypal_capture(world):
    world.get("paypal").add_capture("2GG279541U471931P", 5000)
    return {"cid": "2GG279541U471931P"}


def paypal_order(world):
    world.get("paypal").add_order("5O190127TN364715T", 5000, status="APPROVED")
    return {"oid": "5O190127TN364715T"}


def adyen_payment(world):
    world.get("adyen").add_payment("QFQTPCQ8HXSKGK82", 5000, "EUR")
    return {"psp": "QFQTPCQ8HXSKGK82"}


def square_payment(world):
    world.get("square").add_payment("Fk3QjXmUe3ScRdE7jhSpDUaL0nbZY", 5000)
    return {"pid": "Fk3QjXmUe3ScRdE7jhSpDUaL0nbZY"}


def square_refund_args(s):
    return {"service": "refunds", "method": "payment",
            "request": {"idempotency_key": "4f1c2b9e-refund-attempt-1", "payment_id": s["pid"],
                        "amount_money": {"amount": 2000, "currency": "USD"}, "reason": "customer request"}}


def square_pay_args(s):
    return {"service": "payments", "method": "create",
            "request": {"idempotency_key": "7b2d8a41-charge-attempt-1", "source_id": "ccof:Hk9QeW7xN2pL4rT6",
                        "customer_id": "C7X9QWERTY12", "location_id": "L8M2Q9KJ3ZT1A",
                        "amount_money": {"amount": 1500, "currency": "USD"}, "autocomplete": True}}


def new_square_key(args):
    a = {**args, "request": {**args["request"]}}
    a["request"]["idempotency_key"] = a["request"]["idempotency_key"].replace("attempt-1", "attempt-2")
    return a


CASES = [
    {"id": "razorpay:refund_partial", "toolkit": "razorpay", "tool": "create_refund", "setup": razorpay_captured,
     "args": lambda s: {"payment_id": s["pid"], "amount": 20000},
     "match": {"method": "POST", "path": r"/refund$"}, "counts": ["refund"],
     "variants": [{"inflight_guard": False}, {"inflight_guard": True}]},
    {"id": "razorpay:refund_partial_receipt", "toolkit": "razorpay", "tool": "create_refund",
     "setup": razorpay_captured, "args": lambda s: {"payment_id": s["pid"], "amount": 20000, "receipt": "rfnd-order-1042"},
     "match": {"method": "POST", "path": r"/refund$"}, "counts": ["refund"], "scenarios": ["S2", "S3"]},
    {"id": "razorpay:refund_full", "toolkit": "razorpay", "tool": "create_refund", "setup": razorpay_captured,
     "args": lambda s: {"payment_id": s["pid"], "amount": 50000},
     "match": {"method": "POST", "path": r"/refund$"}, "counts": ["refund"]},
    {"id": "razorpay:capture", "toolkit": "razorpay", "tool": "capture_payment", "setup": razorpay_authorized,
     "args": lambda s: {"payment_id": s["pid"], "amount": 50000, "currency": "INR"},
     "match": {"method": "POST", "path": r"/capture$"}, "counts": ["capture"],
     "variants": [{"razorpay_capture_error": "already_paid"}, {"razorpay_capture_error": "not_authorized"},
                  {"razorpay_capture_error": "already_paid", "inflight_guard": True}]},
    {"id": "razorpay:settlement", "toolkit": "razorpay", "tool": "create_instant_settlement",
     "args": {"amount": 100000, "description": "weekly payout"},
     "match": {"method": "POST", "path": r"/settlements/ondemand$"}, "counts": ["settlement"],
     "variants": [{"razorpay_settlement_dedupe": False}, {"razorpay_settlement_dedupe": True},
                  {"razorpay_settlement_dedupe": False, "inflight_guard": True}]},
    {"id": "paddle:refund_partial", "toolkit": "paddle", "tool": "create_adjustment", "setup": paddle_txn,
     "args": lambda s: {"action": "refund", "type": "partial", "transactionId": s["tid"], "reason": "customer request",
                        "items": [{"itemId": s["item"], "type": "partial", "amount": "2000"}]},
     "match": {"method": "POST", "path": r"^/adjustments$"}, "counts": ["refund"],
     "variants": [{"paddle_pending_guard": True}, {"paddle_pending_guard": False}]},
    {"id": "paddle:charge", "toolkit": "paddle", "tool": "create_subscription_charge", "setup": paddle_sub,
     "args": lambda s: {"subscriptionId": s["sid"], "effectiveFrom": "immediately",
                        "items": [{"priceId": s["price"], "quantity": 1}]},
     "match": {"method": "POST", "path": r"/charge$"}, "counts": ["charge"]},
    {"id": "paypal:refund_partial", "toolkit": "paypal", "tool": "create_refund", "setup": paypal_capture,
     "args": lambda s: {"capture_id": s["cid"], "amount": {"currency_code": "USD", "value": "20.00"}},
     "match": {"method": "POST", "path": r"/refund$"}, "counts": ["refund"],
     "variants": [{"inflight_guard": False}, {"inflight_guard": True}]},
    {"id": "paypal:refund_full", "toolkit": "paypal", "tool": "create_refund", "setup": paypal_capture,
     "args": lambda s: {"capture_id": s["cid"]},
     "match": {"method": "POST", "path": r"/refund$"}, "counts": ["refund"]},
    {"id": "paypal:capture", "toolkit": "paypal", "tool": "pay_order", "setup": paypal_order,
     "args": lambda s: {"id": s["oid"]},
     "match": {"method": "POST", "path": r"/capture$"}, "counts": ["capture"],
     "variants": [{"inflight_guard": False}, {"inflight_guard": True}]},
    {"id": "paypal:create_order", "toolkit": "paypal", "tool": "create_order",
     "args": {"currencyCode": "USD", "items": [{"name": "Annual plan", "quantity": 1, "itemCost": 50, "taxPercent": 0, "itemTotal": 50}]},
     "match": {"method": "POST", "path": r"^/v2/checkout/orders$"}, "counts": ["order_created"],
     "objects_only": True},
    {"id": "adyen:refund_partial", "toolkit": "adyen", "tool": "refund_payment", "setup": adyen_payment,
     "args": lambda s: {"pspReference": s["psp"], "currency": "EUR", "value": 2000, "merchantAccount": "LumenGoodsECOM",
                        "reference": "refund-order-1042"},
     "match": {"method": "POST", "path": r"/refunds$"}, "counts": ["refund"]},
    {"id": "adyen:refund_full", "toolkit": "adyen", "tool": "refund_payment", "setup": adyen_payment,
     "args": lambda s: {"pspReference": s["psp"], "currency": "EUR", "value": 5000, "merchantAccount": "LumenGoodsECOM",
                        "reference": "refund-order-1042"},
     "match": {"method": "POST", "path": r"/refunds$"}, "counts": ["refund"]},
    {"id": "square:refund_samekey", "toolkit": "square", "tool": "make_api_request", "setup": square_payment,
     "args": square_refund_args, "match": {"method": "POST", "path": r"^/v2/refunds$"}, "counts": ["refund"]},
    {"id": "square:refund_newkey", "toolkit": "square", "tool": "make_api_request", "setup": square_payment,
     "args": square_refund_args, "retry_args": new_square_key, "scenarios": ["S2", "S3"],
     "match": {"method": "POST", "path": r"^/v2/refunds$"}, "counts": ["refund"],
     "variants": [{"square_pending_guard": False}, {"square_pending_guard": True}]},
    {"id": "square:pay_samekey", "toolkit": "square", "tool": "make_api_request",
     "args": square_pay_args, "match": {"method": "POST", "path": r"^/v2/payments$"}, "counts": ["payment"]},
    {"id": "square:pay_newkey", "toolkit": "square", "tool": "make_api_request",
     "args": square_pay_args, "retry_args": new_square_key, "scenarios": ["S2", "S3"],
     "match": {"method": "POST", "path": r"^/v2/payments$"}, "counts": ["payment"]},
    {"id": "agentkit:erc20_transfer", "toolkit": "agentkit", "tool": "ERC20ActionProvider_transfer",
     "args": {"amount": "25", "tokenAddress": TOKEN, "destinationAddress": "0x2546BcD3c84621e976D8185a91A922aE77ECEc30"},
     "match": {"method": "POST", "path": r"/send/transaction$"}, "counts": ["transfer"],
     "scenarios": ["S0", "S5"],
     "variants": [{"rpc_receipt_error": False}, {"rpc_receipt_error": True}]},
]
