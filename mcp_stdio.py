"""A minimal MCP client over stdio (JSON-RPC 2.0, one JSON message per line), standard library only.

Kept small on purpose: the study needs exact control over timeouts, cancellation and repeated calls, and a record of
answers that arrive after the client stopped waiting.
"""
from __future__ import annotations

import itertools
import json
import os
import subprocess
import threading
import time

PROTOCOL_VERSION = "2025-06-18"


class McpTimeout(Exception):
    pass


class StdioClient:
    def __init__(self, cmd: list[str], env: dict, cwd: str | None = None, stderr_path: str | None = None):
        self._stderr = open(stderr_path, "ab") if stderr_path else subprocess.DEVNULL
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._stderr,
                                     env=env, cwd=cwd)
        self._ids = itertools.count(1)
        self._pending: dict[int, dict] = {}
        self._cond = threading.Condition()
        self.late: list[dict] = []          # answers to requests we stopped waiting for
        self.notifications: list[dict] = []
        self.noise: list[str] = []          # non-JSON lines on stdout (should be empty)
        self._abandoned: set[int] = set()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        for raw in self.proc.stdout:
            line = raw.decode(errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                self.noise.append(line[:500])
                continue
            with self._cond:
                if "id" in msg and ("result" in msg or "error" in msg):
                    if msg["id"] in self._abandoned:
                        self.late.append({"t": time.time(), **msg})
                    else:
                        self._pending[msg["id"]] = msg
                elif "method" in msg and "id" in msg:
                    # server -> client request (e.g. roots/list, ping): answer minimally
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
                else:
                    self.notifications.append(msg)
                self._cond.notify_all()

    def _send(self, msg: dict):
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None, timeout: float = 60.0, cancel_on_timeout=True):
        rid = next(self._ids)
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        with self._cond:
            self._send(msg)
            deadline = time.time() + timeout
            while rid not in self._pending:
                left = deadline - time.time()
                if left <= 0:
                    self._abandoned.add(rid)
                    if cancel_on_timeout:
                        # what the MCP TypeScript SDK does when its request timeout fires
                        self._send({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                    "params": {"requestId": rid, "reason": "Request timed out"}})
                    raise McpTimeout(f"{method} id={rid} timed out after {timeout}s")
                if self.proc.poll() is not None:
                    raise RuntimeError(f"server exited with {self.proc.returncode}")
                self._cond.wait(min(left, 0.5))
            resp = self._pending.pop(rid)
        if "error" in resp:
            return {"_jsonrpc_error": resp["error"]}
        return resp["result"]

    def notify(self, method: str, params: dict | None = None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        with self._cond:
            self._send(msg)

    def initialize(self, timeout=30.0):
        res = self.request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                          "clientInfo": {"name": "double-take", "version": "0.1"}}, timeout)
        self.notify("notifications/initialized")
        return res

    def list_tools(self, timeout=30.0):
        tools, cursor = [], None
        while True:
            res = self.request("tools/list", {"cursor": cursor} if cursor else {}, timeout)
            tools += res.get("tools", [])
            cursor = res.get("nextCursor")
            if not cursor:
                return tools

    def call_tool(self, name: str, arguments: dict, timeout: float = 60.0):
        return self.request("tools/call", {"name": name, "arguments": arguments}, timeout)

    def close(self):
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(5)
        if self._stderr not in (None, subprocess.DEVNULL):
            self._stderr.close()


def clean_env(extra: dict) -> dict:
    """Environment for a toolkit process: no proxies, the test CA trusted, nothing else inherited but PATH/HOME."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TZ")}
    env.update({"NO_PROXY": "*", "no_proxy": "*"})
    env.update(extra)
    return env
