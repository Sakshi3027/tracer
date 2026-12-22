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
    e.last = last  # not part of the event; collect() uses it and drops it
    return e


def snapshot(kube, cloud: str, now: float) -> dict:
    """Each event object's count and last time, taken before the fault.
    Kubernetes keeps one object per repeating event and just bumps its
    count, so without this a warning that also fired in an earlier incident
    looks as old as that incident."""
    out = {"t": now, "events": {}}
    for item in kube.get_json(cloud, "events", "-A")["items"]:
        out["events"][item["metadata"]["uid"]] = (
            int(item.get("count") or 1),
            ts(item.get("lastTimestamp")) or ts(item.get("eventTime")) or 0.0)
    return out


def collect(kube, cloud: str, start: float, end: float, baseline: dict | None = None
            ) -> list[Event]:
    items = kube.get_json(cloud, "events", "-A")["items"]
    seen = (baseline or {}).get("events", {})
    base_t = (baseline or {}).get("t", start)
    out = []
    for item in items:
        e = from_k8s(cloud, item)
        if e is None or e.last < start or e.t > end:
            continue
        uid = item["metadata"].get("uid")
        if uid in seen:
            count0, last0 = seen[uid]
            new = e.count - count0
            if new <= 0:
                continue  # nothing since the snapshot
            if base_t - last0 < 120:
                # it was already firing when the snapshot was taken: a standing
                # condition, unless it got much more frequent
                life = max(last0 - e.t, 1.0)
                rate_before, rate_now = count0 / life, new / max(e.last - base_t, 1.0)
                if rate_now < 5 * rate_before:
                    continue
            # it fired again after the snapshot: the new run of it started no
            # earlier than the snapshot, and (spread evenly) about here
            gap = e.last - max(last0, base_t)
            e.t = max(base_t, e.last - gap * (new - 1) / new) if new > 1 else e.last
            e.count = new
        elif e.t < start:
            e.t = start  # appeared before the window but after nobody looked; rare
        del e.last
        out.append(e)
    return sorted(out, key=lambda e: e.t)
