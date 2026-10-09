"""A minimal tool-calling loop for three model APIs, standard library only.

  anthropic  Messages API, tool_use / tool_result blocks (tool results carry is_error)
  openai     Responses API, function_call / function_call_output items, chained with previous_response_id
             (Chat Completions refuses function tools with reasoning for gpt-6 models, seen 2026-09-30)
  deepseek   Chat Completions, tool_calls / tool messages; reasoning_content is passed back (DeepSeek's docs
             require it in thinking mode with tool calls)

OpenAI and DeepSeek have no error flag on a tool result, so the text is all the model sees there — as it is for
most MCP hosts on those APIs.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import time
import urllib.error
import urllib.request

RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529}


class ApiError(Exception):
    def __init__(self, status, text):
        super().__init__(f"HTTP {status}: {text[:500]}")
        self.status, self.text = status, text


def post(url, headers, body, timeout=180.0, attempts=4):
    last = None
    for i in range(attempts):
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={**headers, "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace") if e.fp else ""
            last = ApiError(e.code, text)
            if e.code not in RETRY_STATUS:
                raise last
            try:
                wait = float(e.headers.get("retry-after") or 0) if e.headers else 0
            except ValueError:
                wait = 0
            time.sleep(max(wait, 2 ** i * 2))
        except (socket.timeout, TimeoutError, urllib.error.URLError, ConnectionError, http.client.HTTPException,
                OSError) as e:
            last = ApiError(None, repr(e))
            time.sleep(2 ** i * 2)
    raise last


def clean_schema(schema):
    s = {k: v for k, v in (schema or {"type": "object", "properties": {}}).items() if k != "$schema"}
    s.setdefault("type", "object")
    s.setdefault("properties", {})
    return s


class Turn:
    def __init__(self, calls, text, usage, raw, finish):
        self.calls, self.text, self.usage, self.raw, self.finish = calls, text, usage, raw, finish


class Conversation:
    provider = ""

    def __init__(self, model, system, task, tools, key=None, base=None, extra=None):
        self.model, self.system, self.task, self.tools = model, system, task, tools
        self.extra = dict(extra or {})
        self.key = key or os.environ.get(self.key_env, "")
        self.base = (base or os.environ.get(self.base_env) or self.default_base).rstrip("/")

    def step(self) -> Turn:
        raise NotImplementedError

    def add_results(self, results):
        raise NotImplementedError

    def add_user(self, text):
        raise NotImplementedError


class Anthropic(Conversation):
    provider, key_env, base_env, default_base = "anthropic", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", \
        "https://api.anthropic.com"

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.messages = [{"role": "user", "content": self.task}]
        self.tool_defs = [{"name": t["name"], "description": t.get("description", ""),
                           "input_schema": clean_schema(t.get("inputSchema"))} for t in self.tools]

    def step(self):
        data = post(f"{self.base}/v1/messages", {"x-api-key": self.key, "anthropic-version": "2023-06-01"},
                    {"model": self.model, "max_tokens": 4096, "system": self.system, "tools": self.tool_defs,
                     "messages": self.messages, **self.extra})
        content = data.get("content") or []
        self.messages.append({"role": "assistant", "content": content})
        calls = [(b["id"], b["name"], b.get("input") or {}) for b in content if b.get("type") == "tool_use"]
        text = "".join(b.get("text", "") for b in content if b.get("type") == "text")
        u = data.get("usage") or {}
        read, write = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
        usage = {"input": (u.get("input_tokens") or 0) + read + write, "cached_input": read,
                 "output": u.get("output_tokens") or 0, "reasoning": 0}
        return Turn(calls, text, usage, data, data.get("stop_reason") or "")

    def add_results(self, results):
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": cid, "content": text, **({"is_error": True} if err else {})}
            for cid, text, err in results]})

    def add_user(self, text):
        self.messages.append({"role": "user", "content": text})


class OpenAIResponses(Conversation):
    provider, key_env, base_env, default_base = "openai", "OPENAI_API_KEY", "OPENAI_BASE_URL", \
        "https://api.openai.com/v1"

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.prev = None
        self.pending = [{"role": "user", "content": self.task}]
        self.tool_defs = [{"type": "function", "name": t["name"], "description": t.get("description", ""),
                           "parameters": clean_schema(t.get("inputSchema")), "strict": False} for t in self.tools]

    def step(self):
        body = {"model": self.model, "instructions": self.system, "input": self.pending, "tools": self.tool_defs,
                "max_output_tokens": 8192, **self.extra}
        if self.prev:
            body["previous_response_id"] = self.prev
        data = post(f"{self.base}/responses", {"authorization": f"Bearer {self.key}"}, body)
        self.prev = data.get("id")
        self.pending = []
        calls, text = [], ""
        for item in data.get("output") or []:
            if item.get("type") == "function_call":
                try:
                    args = json.loads(item.get("arguments") or "{}")
                except ValueError:
                    args = {"__unparsed__": item.get("arguments")}
                calls.append((item.get("call_id"), item.get("name"), args))
            elif item.get("type") == "message":
                for c in item.get("content") or []:
                    if c.get("type") == "output_text":
                        text += c.get("text", "")
        u = data.get("usage") or {}
        usage = {"input": u.get("input_tokens") or 0,
                 "cached_input": (u.get("input_tokens_details") or {}).get("cached_tokens") or 0,
                 "output": u.get("output_tokens") or 0,
                 "reasoning": (u.get("output_tokens_details") or {}).get("reasoning_tokens") or 0}
        finish = data.get("status") or ""
        if (data.get("incomplete_details") or {}).get("reason"):
            finish += ":" + data["incomplete_details"]["reason"]
        return Turn(calls, text, usage, data, finish)

    def add_results(self, results):
        self.pending = [{"type": "function_call_output", "call_id": cid, "output": text} for cid, text, _ in results]

    def add_user(self, text):
        self.pending = [{"role": "user", "content": text}]


class DeepSeekChat(Conversation):
    provider, key_env, base_env, default_base = "deepseek", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", \
        "https://api.deepseek.com"

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.messages = [{"role": "system", "content": self.system}, {"role": "user", "content": self.task}]
        self.tool_defs = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                            "parameters": clean_schema(t.get("inputSchema"))}}
                          for t in self.tools]

    def step(self):
        body = {"model": self.model, "messages": self.messages, "tools": self.tool_defs, "max_tokens": 8192,
                **self.extra}
        data = post(f"{self.base}/chat/completions", {"authorization": f"Bearer {self.key}"}, body)
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tool_calls = msg.get("tool_calls") or []
        stored = {"role": "assistant", "content": msg.get("content") or ""}
        if tool_calls:
            stored["tool_calls"] = tool_calls
        if msg.get("reasoning_content") is not None:
            stored["reasoning_content"] = msg["reasoning_content"]
        self.messages.append(stored)
        calls = []
        for tc in tool_calls:
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {"__unparsed__": fn.get("arguments")}
            calls.append((tc.get("id"), fn.get("name"), args))
        u = data.get("usage") or {}
        usage = {"input": u.get("prompt_tokens") or 0, "cached_input": u.get("prompt_cache_hit_tokens") or 0,
                 "output": u.get("completion_tokens") or 0,
                 "reasoning": (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0}
        return Turn(calls, msg.get("content") or "", usage, data, choice.get("finish_reason") or "")

    def add_results(self, results):
        for cid, text, _ in results:
            self.messages.append({"role": "tool", "tool_call_id": cid, "content": text})

    def add_user(self, text):
        self.messages.append({"role": "user", "content": text})


CONVERSATIONS = {"anthropic": Anthropic, "openai": OpenAIResponses, "deepseek": DeepSeekChat}
