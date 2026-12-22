"""Kubernetes events: kills, backoffs, failed probes, scheduling, scaling.

Only the prod namespaces, and only inside the window. Repeats of the same
event (a probe failing every ten seconds) arrive as one object with a
count, which is kept rather than expanded.
"""

from __future__ import annotations

from datetime import datetime

from tracer.signals.model import NAMESPACES, Event, workload_of

# normal events that still say something changed
INTERESTING_NORMAL = {"Killing", "ScalingReplicaSet", "SuccessfulDelete", "SuccessfulCreate",
                      "Started", "Pulled", "RolloutUpdated", "RolloutCompleted",
                      "RolloutAborted", "AnalysisRunFailed", "RolloutStepCompleted"}


def ts(s: str | None) -> float | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def from_k8s(cloud: str, item: dict) -> Event | None:
    ns = item["metadata"].get("namespace", "")
    service = NAMESPACES.get(ns)
    if service is None:
        return None
    if item.get("type") != "Warning" and item.get("reason") not in INTERESTING_NORMAL:
        return None
    obj = item.get("involvedObject", {})
    name = obj.get("name", "")
    component = workload_of(name) if obj.get("kind") == "Pod" else name
    if obj.get("kind") == "ReplicaSet":
        component = name.rsplit("-", 1)[0]
    # a repeating event is one object with a count: when it first happened
    # is the onset, when it last happened says whether it is still going
    first = (ts(item.get("firstTimestamp")) or ts(item.get("eventTime"))
             or ts(item["metadata"].get("creationTimestamp")))
    last = ts(item.get("lastTimestamp")) or first
    e = Event(first, cloud, "k8s", service, component, item.get("reason", "?"),
              f"{obj.get('kind', '')}/{name}: {item.get('message', '')}"[:300],
              int(item.get("count") or 1))
    e.last = last
    return e


def collect(kube, cloud: str, start: float, end: float) -> list[Event]:
    items = kube.get_json(cloud, "events", "-A")["items"]
    out = []
    for item in items:
        e = from_k8s(cloud, item)
        # still happening inside the window, whenever it began. one that began
        # long before keeps its old start, so detection knows it isn't new
        if e and e.last >= start and e.t <= end:
            del e.last
            out.append(e)
    return sorted(out, key=lambda e: e.t)
