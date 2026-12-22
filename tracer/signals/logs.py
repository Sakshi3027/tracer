"""Error lines from the app pods, grouped into templates.

A crashing service prints the same few lines over and over with different
ids and numbers. Replacing those with placeholders turns thousands of lines
into a handful of templates, each with a count and the first time it
appeared, which is what matters: the first error is usually closer to the
cause than the loudest one.
"""

from __future__ import annotations

import re
from datetime import datetime

from tracer.signals.model import NAMESPACES, Event, workload_of

ERRORISH = re.compile(
    r"\b(ERROR|FATAL|WARN|panic|exception|refused|timed? ?out|timeout|unavailable|"
    r"could not|cannot|failed|denied|reset by peer|OOM|no route|deadline)\b", re.IGNORECASE)

ANSI = re.compile(r"\x1b\[[0-9;]*m")

_SUBS = [
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<uuid>"),
    (re.compile(r"\b\d+\.\d+\.\d+\.\d+(:\d+)?\b"), "<ip>"),
    (re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{12,}\b", re.I), "<hex>"),
    (re.compile(r"\d+"), "<n>"),
    # timestamps, versions and durations end up as runs of numbers: one is enough
    (re.compile(r"<n>(?:[-:.,T]<n>)+Z?"), "<n>"),
]


def template(line: str) -> str:
    line = ANSI.sub("", line)
    for pat, rep in _SUBS:
        line = pat.sub(rep, line)
    return re.sub(r"\s+", " ", line).strip()[:240]


def parse(cloud: str, service: str, component: str, text: str,
          start: float, end: float) -> list[Event]:
    seen: dict[str, Event] = {}
    for raw in text.splitlines():
        stamp, _, line = raw.partition(" ")
        try:
            t = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        line = ANSI.sub("", line)
        if not (start <= t <= end) or not ERRORISH.search(line):
            continue
        key = template(line)
        if key in seen:
            seen[key].count += 1
        else:
            seen[key] = Event(t, cloud, "log", service, component, "log:error", key)
    return list(seen.values())


def collect(kube, cloud: str, start: float, end: float) -> list[Event]:
    since = datetime.fromtimestamp(start).astimezone().isoformat()
    out = []
    for ns, service in NAMESPACES.items():
        for pod in kube.get_json(cloud, "-n", ns, "pods")["items"]:
            name = pod["metadata"]["name"]
            statuses = {s["name"]: s for s in pod.get("status", {}).get("containerStatuses", [])}
            for c in pod["spec"]["containers"]:
                runs = [False]
                if statuses.get(c["name"], {}).get("restartCount", 0) > 0:
                    runs.append(True)  # the crashed run's last words
                for previous in runs:
                    args = ["-n", ns, "logs", name, "-c", c["name"], "--timestamps",
                            f"--since-time={since}", "--tail=3000"]
                    if previous:
                        args.append("--previous")
                    try:
                        text = kube.kubectl(cloud, *args)
                    except Exception:  # noqa: BLE001  (a pod that never started has no logs)
                        continue
                    out += parse(cloud, service, workload_of(name), text, start, end)
    return sorted(out, key=lambda e: e.t)
