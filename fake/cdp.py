"""Coinbase CDP API v2 (EVM server accounts) and a minimal EVM JSON-RPC node (provider-semantics.md, section CDP).

`X-Idempotency-Key` (optional, UUID v4) replays the first result for 24 h; a reused key with a different body gets
422 idempotency_error; a duplicate while the first is still in flight gets 409. A request without a key is a new
transaction.
"""
from __future__ import annotations

import hashlib
import time

from . import det
from .core import Provider, Request, Response

ACCOUNT = "0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf"
TOKEN = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"     # USDC on Base


# ---- RLP (decode only, enough for an EIP-1559 transaction) -------------------------------------------------------

def _rlp(data: bytes, i=0):
    b = data[i]
    if b < 0x80:
        return data[i:i + 1], i + 1
    if b < 0xB8:
        n = b - 0x80
        return data[i + 1:i + 1 + n], i + 1 + n
    if b < 0xC0:
        ln = b - 0xB7
        n = int.from_bytes(data[i + 1:i + 1 + ln], "big")
        return data[i + 1 + ln:i + 1 + ln + n], i + 1 + ln + n
    if b < 0xF8:
        n, j = b - 0xC0, i + 1
    else:
        ln = b - 0xF7
        n, j = int.from_bytes(data[i + 1:i + 1 + ln], "big"), i + 1 + ln
    end, items = j + n, []
    while j < end:
        item, j = _rlp(data, j)
        items.append(item)
    return items, end


def decode_tx(hex_tx: str) -> dict:
    raw = bytes.fromhex(hex_tx[2:] if hex_tx.startswith("0x") else hex_tx)
    if raw and raw[0] == 0x02:
        fields, _ = _rlp(raw, 1)
        names = ["chainId", "nonce", "maxPriorityFeePerGas", "maxFeePerGas", "gas", "to", "value", "data"]
    else:
        fields, _ = _rlp(raw, 0)
        names = ["nonce", "gasPrice", "gas", "to", "value", "data"]
    out = {}
    for name, val in zip(names, fields):
        if isinstance(val, bytes):
            out[name] = "0x" + val.hex() if name in ("to", "data") else int.from_bytes(val, "big") if val else None
    return out


class Cdp(Provider):
    name = "cdp"
    hosts = ("api.cdp.coinbase.com",)

    def reset(self):
        self.keys = {}
        self.sent = []          # list of tx dicts
        self.nonce = 7

    def handle(self, req: Request) -> Response:
        path = req.path[len("/platform"):] if req.path.startswith("/platform") else req.path
        parts = path.strip("/").split("/")
        if req.method == "GET" and parts[:3] == ["v2", "evm", "accounts"] and len(parts) == 4:
            return Response(200, {"address": parts[3], "name": "treasury", "policies": [],
                                  "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:00Z"})
        if req.method == "POST" and parts[:3] == ["v2", "evm", "accounts"] and parts[4:] == ["send", "transaction"]:
            key = req.headers.get("x-idempotency-key")
            if key:
                h = hashlib.sha256(req.body or b"").hexdigest()
                if key in self.keys:
                    prior_h, prior = self.keys[key]
                    if prior_h != h:
                        return Response(422, {"errorType": "idempotency_error", "errorMessage":
                                              "Idempotency key reused with a different request body"})
                    return prior
                resp = self._send(req, parts[3])
                self.keys[key] = (h, resp)
                return resp
            return self._send(req, parts[3])
        return Response(404, {"errorType": "not_found", "errorMessage": f"{req.method} {req.path}"})

    def _send(self, req, address):
        body = req.json() or {}
        tx = decode_tx(body.get("transaction", "0x"))
        if tx.get("nonce") is None:
            tx["nonce"] = self.nonce
            self.nonce += 1
        txhash = "0x" + det.hexbytes(32)
        tx.update(hash=txhash, frm=address, network=body.get("network"), t=time.time())
        self.sent.append(tx)
        self.world.get("evm_rpc").receipts[txhash] = tx
        data = tx.get("data") or "0x"
        if data.startswith("0xa9059cbb") and len(data) >= 138:          # ERC-20 transfer(address,uint256)
            self.move("transfer", int(data[74:138], 16) / 1e6, "USDC", txhash, req, to="0x" + data[34:74])
        else:
            self.move("transfer", (tx.get("value") or 0) / 1e18, "ETH", txhash, req, to=tx.get("to"))
        return Response(200, {"transactionHash": txhash})


MULTICALL3 = "0xca11bde05977b3631167028862be2a173976ca11"


def _word(n: int) -> str:
    return n.to_bytes(32, "big").hex()


def _abi_string(text: str) -> str:
    b = text.encode()
    return _word(32) + _word(len(b)) + b.ljust((len(b) + 31) // 32 * 32, b"\0").hex()


INITIAL_TOKEN_BALANCE = 1_284_520_000            # 1,284.52 USDC (6 decimals) for every address


def token_call(data: str, balance_of=None):
    """Answer an ERC-20 read on the fake token; None for anything else."""
    sel = data[:10]
    if sel == "0x313ce567":                       # decimals()
        return _word(6)
    if sel == "0x70a08231":                       # balanceOf(address)
        addr = "0x" + data[34:74]
        return _word(balance_of(addr) if balance_of else INITIAL_TOKEN_BALANCE)
    if sel == "0x06fdde03":                       # name()
        return _abi_string("USD Coin")
    if sel == "0x95d89b41":                       # symbol()
        return _abi_string("USDC")
    return None


def multicall3(data: str, balance_of=None) -> str:
    """aggregate3((address target, bool allowFailure, bytes callData)[]) -> (bool success, bytes returnData)[]"""
    raw = bytes.fromhex(data[10:])
    word = lambda i: int.from_bytes(raw[i:i + 32], "big")
    arr = word(0)
    n = word(arr)
    base = arr + 32
    results = []
    for k in range(n):
        t = base + word(base + 32 * k)
        target = "0x" + raw[t + 12:t + 32].hex()
        boff = t + word(t + 64)
        blen = word(boff)
        call = "0x" + raw[boff + 32:boff + 32 + blen].hex()
        ret = token_call(call, balance_of) if target.lower() == TOKEN.lower() else None
        results.append((ret is not None, bytes.fromhex(ret or "")))
    out_heads, out_tails, offset = [], [], 32 * n
    for ok, rd in results:
        padded = rd.ljust((len(rd) + 31) // 32 * 32, b"\0")
        tup = _word(int(ok)) + _word(64) + _word(len(rd)) + padded.hex()
        out_heads.append(_word(offset))
        out_tails.append(tup)
        offset += len(tup) // 2
    return "0x" + _word(32) + _word(n) + "".join(out_heads) + "".join(out_tails)


class EvmRpc(Provider):
    """Just enough JSON-RPC for viem's public client: chain id, balances, receipts."""
    name = "evm_rpc"
    hosts = ("mainnet.base.org",)

    def reset(self):
        self.receipts = {}
        self.block = 1000

    def token_balance(self, address: str) -> int:
        """Balances follow the token transfers the fake CDP accepted (they count as mined at once)."""
        bal = INITIAL_TOKEN_BALANCE
        for tx in self.world.get("cdp").sent:
            data = tx.get("data") or ""
            if (tx.get("to") or "").lower() != TOKEN.lower() or not data.startswith("0xa9059cbb"):
                continue
            to, amount = "0x" + data[34:74], int(data[74:138], 16)
            if address.lower() == tx["frm"].lower():
                bal -= amount
            if address.lower() == to.lower():
                bal += amount
        return bal

    def handle(self, req: Request) -> Response:
        payload = req.json()
        batch = isinstance(payload, list)
        out = [self._one(p) for p in (payload if batch else [payload])]
        return Response(200, out if batch else out[0])

    def _one(self, p):
        m, params = p.get("method"), p.get("params", [])
        self.block += 1
        result = None
        if m == "eth_chainId":
            result = hex(8453)                        # base
        elif m == "eth_blockNumber":
            result = hex(self.block)
        elif m == "eth_getBalance":
            result = hex(5 * 10 ** 18)
        elif m == "eth_getTransactionReceipt":
            tx = self.receipts.get(params[0])
            if self.world.variants.get("rpc_receipt_error"):
                return {"jsonrpc": "2.0", "id": p.get("id"), "error": {"code": -32603, "message": "Internal error"}}
            if tx:
                result = {"transactionHash": params[0], "status": "0x1", "blockNumber": hex(self.block - 1),
                          "blockHash": "0x" + "ab" * 32, "transactionIndex": "0x0", "from": tx["frm"],
                          "to": tx.get("to"), "gasUsed": "0x5208", "cumulativeGasUsed": "0x5208",
                          "effectiveGasPrice": "0x3b9aca00", "logs": [], "logsBloom": "0x" + "00" * 256,
                          "type": "0x2", "contractAddress": None}
        elif m == "eth_getTransactionByHash":
            tx = self.receipts.get(params[0])
            if tx:
                result = {"hash": params[0], "from": tx["frm"], "to": tx.get("to"), "value": hex(tx.get("value") or 0),
                          "nonce": hex(tx["nonce"]), "blockNumber": hex(self.block - 1), "input": tx.get("data") or "0x",
                          "gas": "0x5208", "type": "0x2", "chainId": hex(8453)}
        elif m == "eth_call":
            data = (params[0] or {}).get("data", "") or (params[0] or {}).get("input", "")
            sel = data[:10]
            to = ((params[0] or {}).get("to") or "").lower()
            if to == MULTICALL3 and sel == "0x82ad56cb":
                result = multicall3(data, self.token_balance)
            elif to == TOKEN.lower() and token_call(data, self.token_balance) is not None:
                result = "0x" + token_call(data, self.token_balance)
            else:
                result = "0x"
        elif m in ("eth_gasPrice", "eth_maxPriorityFeePerGas"):
            result = hex(10 ** 9)
        elif m == "eth_getBlockByNumber":
            result = {"number": hex(self.block), "hash": "0x" + "cd" * 32, "baseFeePerGas": hex(10 ** 9),
                      "timestamp": hex(int(det.now())), "transactions": [], "gasLimit": hex(30_000_000),
                      "gasUsed": "0x0", "parentHash": "0x" + "00" * 32}
        elif m == "eth_getCode":
            result = "0x6080" if (params[0] or "").lower() in (TOKEN.lower(), MULTICALL3) else "0x"
        elif m == "eth_estimateGas":
            result = hex(65000)
        elif m == "eth_getTransactionCount":
            result = hex(self.world.get("cdp").nonce)
        else:
            return {"jsonrpc": "2.0", "id": p.get("id"), "error": {"code": -32601, "message": f"{m} not in fake"}}
        return {"jsonrpc": "2.0", "id": p.get("id"), "result": result}


class Telemetry(Provider):
    """Coinbase's usage-telemetry host. It resolves to the fake like every other host, so nothing leaves the
    container; it always answers 200."""
    name = "telemetry"
    hosts = ("cca-lite.coinbase.com",)

    def handle(self, req: Request) -> Response:
        return Response(200, {})
