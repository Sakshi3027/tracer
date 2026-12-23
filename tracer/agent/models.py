"""The language model behind the investigator, behind one small interface
so it can be swapped: groq's free tier by default, a scripted one in tests.

complete(messages, tools) returns {"content": str | None,
"tool_calls": [{"id", "name", "arguments"}], "usage": {...}}.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request


class ModelError(RuntimeError):
    pass


class Groq:
    """Groq's OpenAI compatible chat api, over plain http."""

    url = "https://api.groq.com/openai/v1/chat/completions"

    def __init__(self, model: str | None = None, api_key: str | None = None, timeout: int = 60):
        self.model = model or os.environ.get("TRACER_MODEL", "openai/gpt-oss-120b")
        self.key = api_key or os.environ.get("GROQ_API_KEY")
        self.timeout = timeout
        if not self.key:
            raise ModelError("no GROQ_API_KEY")

    @property
    def name(self) -> str:
        return f"groq/{self.model}"

    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        body = json.dumps({"model": self.model, "messages": messages, "tools": tools,
                           "tool_choice": "auto", "temperature": 0}).encode()
        for attempt in range(4):
            req = urllib.request.Request(self.url, data=body, method="POST", headers={
                "Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
                # cloudflare in front of groq turns away python's default user agent
                "User-Agent": "tracer/0.1 (+https://github.com/Sakshi3027/tracer)"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                # free tier rate limits: wait as long as it asks, a few times
                detail = e.read()[:300]
                # free tier rate limits: wait as long as it asks, a few times,
                # unless that's longer than anyone investigating would wait
                if e.code == 429 and attempt < 3:
                    wait = float(e.headers.get("retry-after") or 5 * (attempt + 1))
                    if wait > 60:
                        raise ModelError(f"groq rate limit, retry in {wait:.0f}s") from e
                    time.sleep(wait)
                    continue
                # a generation the api couldn't parse, or a call to a tool that
                # doesn't exist, is a one-off: ask again once
                if e.code == 400 and attempt == 0 and (b"failed_generation" in detail
                                                       or b"Tool call validation" in detail):
                    continue
                raise ModelError(f"groq {e.code}: {detail!r}") from e
            except (urllib.error.URLError, TimeoutError) as e:
                raise ModelError(f"groq unreachable: {e}") from e
        msg = data["choices"][0]["message"]
        calls = [{"id": c["id"], "name": c["function"]["name"],
                  "arguments": c["function"].get("arguments") or "{}"}
                 for c in msg.get("tool_calls") or []]
        return {"content": msg.get("content"), "tool_calls": calls, "usage": data.get("usage", {})}


class Scripted:
    """Replays a fixed list of replies, for tests. A reply is either
    {"tool": name, "args": {...}} or {"content": "..."}."""

    name = "scripted"

    def __init__(self, replies: list[dict]):
        self.replies = list(replies)
        self.seen: list[list[dict]] = []

    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        self.seen.append(list(messages))
        if not self.replies:
            raise ModelError("script ran out")
        r = self.replies.pop(0)
        if "tool" in r:
            return {"content": None, "usage": {},
                    "tool_calls": [{"id": f"c{len(self.seen)}", "name": r["tool"],
                                    "arguments": json.dumps(r.get("args", {}))}]}
        return {"content": r["content"], "tool_calls": [], "usage": {}}


def default() -> Groq:
    return Groq()
