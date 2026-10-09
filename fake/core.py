"""A local fake for several payment providers.

One TLS listener answers for every provider hostname (the hosts file points them at 127.0.0.1); the Host header
picks the provider. Providers only implement the rules that decide whether a repeated request is replayed, rejected
or creates a second money movement (see provider-semantics.md). Everything they do is logged.

Faults are applied here, not in the providers, so every provider gets the same behaviour:
  reset  - the provider handles (commits) the request, then the connection is closed without an answer
  delay  - the provider handles (commits) the request, the answer is sent `seconds` later
Each fault rule matches host/method/path and fires `times` times (on the first matching requests).
"""
from __future__ import annotations

import asyncio
import json
import re
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from dataclasses import dataclass, field


@dataclass
class Request:
    conn_id: int
    host: str
    method: str
    path: str          # without the query string
    query: dict
    headers: dict      # lower-cased names
    body: bytes

    def json(self):
        if not self.body:
            return None
        try:
            return json.loads(self.body)
        except ValueError:
            return None

    def form(self):
        return {k: v[-1] for k, v in urllib.parse.parse_qs(self.body.decode(errors="replace")).items()}


@dataclass
class Response:
    status: int
    body: object = None            # dict/list -> JSON, str/bytes -> as is
    headers: dict = field(default_factory=dict)
    authored: bool = False         # True when the documentation does not give this answer: the fake wrote it

    def encode(self) -> bytes:
        if isinstance(self.body, (dict, list)):
            payload = json.dumps(self.body).encode()
            ctype = "application/json"
        elif isinstance(self.body, str):
            payload = self.body.encode()
            ctype = "text/plain"
        elif self.body is None:
            payload = b""
            ctype = None
        else:
            payload = bytes(self.body)
            ctype = "application/octet-stream"
        reason = {200: "OK", 201: "Created", 202: "Accepted", 204: "No Content", 400: "Bad Request",
                  401: "Unauthorized", 404: "Not Found", 409: "Conflict", 422: "Unprocessable Entity",
                  429: "Too Many Requests", 500: "Internal Server Error"}.get(self.status, "Status")
        lines = [f"HTTP/1.1 {self.status} {reason}"]
        hdrs = {k.lower(): v for k, v in self.headers.items()}
        if ctype and "content-type" not in hdrs:
            lines.append(f"Content-Type: {ctype}")
        for k, v in self.headers.items():
            lines.append(f"{k}: {v}")
        lines.append(f"Content-Length: {len(payload)}")
        lines.append("Connection: keep-alive")
        return ("\r\n".join(lines) + "\r\n\r\n").encode() + payload


@dataclass
class Fault:
    mode: str                  # "reset" | "delay"
    host: str = ""             # substring match, "" = any
    method: str = ""           # exact, "" = any
    path: str = ""             # regex (search), "" = any
    times: int = 1
    seconds: float = 0.0
    fired: int = 0

    def matches(self, req: Request) -> bool:
        if self.fired >= self.times:
            return False
        if self.host and self.host not in req.host:
            return False
        if self.method and self.method != req.method:
            return False
        if self.path and not re.search(self.path, req.path):
            return False
        return True


class Provider:
    """Base class. Subclasses set `name`, `hosts` and implement `handle`."""
    name = "base"
    hosts: tuple = ()

    def __init__(self, world: "World"):
        self.world = world

    def reset(self):
        pass

    def handle(self, req: Request) -> Response:      # pragma: no cover - abstract
        return Response(404, {"error": "not implemented"})

    # helpers
    def move(self, kind: str, amount, currency: str, ref: str, request: Request, **extra):
        self.world.movement(self.name, kind, amount, currency, ref, request, **extra)


class World:
    """Shared state: providers, the request log and the ledger of money movements."""

    def __init__(self):
        self.lock = threading.RLock()
        self.providers: list[Provider] = []
        self.faults: list[Fault] = []
        self.log: list[dict] = []
        self.movements: list[dict] = []
        self.variants: dict = {}
        self._ids = 0
        self.inflight: dict = {}       # resource -> number of requests on it that have not been answered yet
        self._claims: list = []        # claims made by the request being handled right now

    def claim(self, resource: str) -> bool:
        """Mark `resource` busy until the current request is answered. False if another request still holds it.
        Used only by providers that document an "operation in progress" rejection."""
        busy = self.inflight.get(resource, 0) > 0
        self.inflight[resource] = self.inflight.get(resource, 0) + 1
        self._claims.append(resource)
        return not busy

    def release(self, claims):
        with self.lock:
            for r in claims:
                self.inflight[r] = max(0, self.inflight.get(r, 0) - 1)

    def add(self, provider_cls):
        p = provider_cls(self)
        self.providers.append(p)
        return p

    def next_id(self) -> int:
        with self.lock:
            self._ids += 1
            return self._ids

    def provider_for(self, host: str):
        host = host.split(":")[0].lower()
        for p in self.providers:
            if host in p.hosts:
                return p
        return None

    def get(self, name: str):
        for p in self.providers:
            if p.name == name:
                return p
        raise KeyError(name)

    def reset(self, variants: dict | None = None, deterministic: bool = False, seed: int = 0, t0: float | None = None):
        from . import det
        self.det = det.reset(deterministic, seed, det.DEFAULT_T0 if t0 is None else t0)
        with self.lock:
            if deterministic:
                self._ids = 0
            self.faults.clear()
            self.log.clear()
            self.movements.clear()
            self.variants = dict(variants or {})
            self.inflight.clear()
            for p in self.providers:
                p.reset()

    def movement(self, provider, kind, amount, currency, ref, request: Request, **extra):
        with self.lock:
            self.movements.append({"t": time.time(), "provider": provider, "kind": kind, "amount": amount,
                                   "currency": currency, "ref": ref, "conn": request.conn_id,
                                   "method": request.method, "path": request.path, **extra})

    def fault_for(self, req: Request):
        with self.lock:
            for f in self.faults:
                if f.matches(req):
                    f.fired += 1
                    return Fault(**{**f.__dict__})
        return None


IDEMPOTENCY_HEADERS = ("idempotency-key", "paypal-request-id", "x-idempotency-key", "x-payout-idempotency")


def key_of(req: Request):
    for h in IDEMPOTENCY_HEADERS:
        if h in req.headers:
            return h, req.headers[h]
    data = req.json()
    if isinstance(data, dict) and "idempotency_key" in data:
        return "body.idempotency_key", data["idempotency_key"]
    if isinstance(data, dict) and data.get("receipt") and req.path.endswith("/refund"):
        return "body.receipt", data["receipt"]          # Razorpay: "receipt is treated as an idempotency key"
    return None, None


class FakeServer:
    def __init__(self, world: World, certfile: str, keyfile: str, host="127.0.0.1", port=443,
                 admin_port=8099, plain_port=None):
        self.world = world
        self.host, self.port, self.admin_port, self.plain_port = host, port, admin_port, plain_port
        self.ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        self.ctx.load_cert_chain(certfile, keyfile)
        self.ctx.set_alpn_protocols(["http/1.1"])
        self._conn_ids = 0
        self.loop = None
        self.thread = None
        self._ready = threading.Event()

    # ---- lifecycle -------------------------------------------------------------------------------------------
    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        if not self._ready.wait(10):
            raise RuntimeError("fake server did not start")

    def _run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

        async def main():
            servers = [await asyncio.start_server(self._client, self.host, self.port, ssl=self.ctx,
                                                  ssl_handshake_timeout=10)]
            if self.plain_port:
                servers.append(await asyncio.start_server(self._client, self.host, self.plain_port))
            self._ready.set()
            await asyncio.gather(*(s.serve_forever() for s in servers))

        try:
            self.loop.run_until_complete(main())
        except asyncio.CancelledError:
            pass

    # ---- connection handling ---------------------------------------------------------------------------------
    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._conn_ids += 1
        conn_id = self._conn_ids
        try:
            while True:
                req = await self._read_request(reader, conn_id)
                if req is None:
                    break
                keep = await self._serve(req, writer)
                if not keep:
                    break
        except (ConnectionError, asyncio.IncompleteReadError, ssl.SSLError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _read_request(self, reader, conn_id):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            return None
        lines = head.decode("latin-1").split("\r\n")
        method, target, _ = lines[0].split(" ", 2)
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        body = b""
        if headers.get("transfer-encoding", "").lower() == "chunked":
            while True:
                size_line = await reader.readuntil(b"\r\n")
                size = int(size_line.split(b";")[0].strip(), 16)
                if size == 0:
                    await reader.readuntil(b"\r\n")
                    break
                body += await reader.readexactly(size)
                await reader.readexactly(2)
        elif "content-length" in headers:
            body = await reader.readexactly(int(headers["content-length"]))
        parsed = urllib.parse.urlsplit(target)
        path = parsed.path
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        host = headers.get("host", "")
        return Request(conn_id, host, method.upper(), path, query, headers, body)

    async def _serve(self, req: Request, writer: asyncio.StreamWriter) -> bool:
        provider = self.world.provider_for(req.host)
        fault = self.world.fault_for(req)
        with self.world.lock:
            n_before = len(self.world.movements)
            self.world._claims = []
            if provider is None:
                resp = Response(404, {"error": f"no fake provider for host {req.host}"})
            else:
                try:
                    resp = provider.handle(req)
                except Exception as exc:  # a bug in the fake must be visible, not silent
                    resp = Response(500, {"error": f"fake provider crashed: {exc!r}"})
            moved = self.world.movements[n_before:]
            key_name, key_value = key_of(req)
            entry = {"t": time.time(), "conn": req.conn_id, "host": req.host, "method": req.method,
                     "path": req.path, "query": req.query, "key_name": key_name, "key": key_value,
                     "body": req.json() if req.json() is not None else req.body.decode(errors="replace")[:2000],
                     "status": resp.status, "response": resp.body, "fault": fault.mode if fault else None,
                     "movements": len(moved), "authored": resp.authored}
            self.world.log.append(entry)
            claims = list(self.world._claims)
        try:
            return await self._answer(req, writer, resp, fault)
        finally:
            self.world.release(claims)

    async def _answer(self, req, writer, resp, fault) -> bool:
        if fault and fault.mode == "reset":
            sock = writer.get_extra_info("socket")
            try:
                if sock is not None:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            except OSError:
                pass
            writer.transport.abort()
            return False
        if fault and fault.mode == "delay":
            await asyncio.sleep(fault.seconds)
        try:
            writer.write(resp.encode())
            await writer.drain()
        except (ConnectionError, RuntimeError):
            return False
        return req.headers.get("connection", "").lower() != "close"
