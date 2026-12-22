"""The global router's log: which cloud each host was sent to, and when
upstreams failed. It sits in front of both clouds, so it sees a cloud
disappear even when that cloud can't be asked anything."""

from __future__ import annotations

import re
import time
from pathlib import Path

from tracer.signals.model import Event

HOST_SERVICE = {"ledger.orbit.local": "ledger", "conveyor.orbit.local": "conveyor",
                "hello.orbit.local": "hello", "raft-kv.orbit.local": "raft-kv"}

LINE = re.compile(r"^(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}) (\w+) (.+?)( \w+=.*)?$")
KINDS = {"cloud down": "cloud-down", "cloud up": "cloud-up", "traffic moved": "traffic-moved",
         "upstream error": "upstream-error", "primary down hook": "failover-hook"}


def parse(text: str, start: float, end: float) -> list[Event]:
    out: dict[tuple, Event] = {}
    for raw in text.splitlines():
        m = LINE.match(raw)
        if not m:
            continue
        t = time.mktime(time.strptime(m.group(1), "%Y/%m/%d %H:%M:%S"))
        kind = KINDS.get(m.group(3))
        if kind is None or not start <= t <= end:
            continue
        kv = dict(re.findall(r"(\w+)=(\S+)", m.group(4) or ""))
        host = kv.get("host", "")
        cloud = kv.get("cloud") or kv.get("from") or "?"
        service = HOST_SERVICE.get(host, host)
        detail = " ".join(f"{k}={v}" for k, v in kv.items())
        if kind == "upstream-error":  # one per request: fold them per host and cloud
            key = (kind, host, cloud)
            if key in out:
                out[key].count += 1
                continue
            out[key] = Event(t, cloud, "router", service, f"cloud/{cloud}", kind, detail)
        else:
            out[(kind, host, cloud, t)] = Event(t, cloud, "router", service, f"cloud/{cloud}",
                                                kind, detail)
    return sorted(out.values(), key=lambda e: e.t)


def collect(path: Path, start: float, end: float) -> list[Event]:
    return parse(path.read_text(errors="replace"), start, end) if path.exists() else []
