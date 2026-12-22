"""What every collector produces: point events on a timeline, and metric series.

An event is something that happened at a moment: a pod was killed, a new
ReplicaSet appeared, the router moved traffic, a log line started repeating.
A series is a number over time: error ratio, latency, memory, raft leader.
Both carry the same few labels, so later phases can line them up by service
and component no matter where they came from.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

# prod namespaces and the service each one belongs to. data is shared
# infrastructure: its own service, so a broken database isn't blamed on the
# app that happens to notice it first
NAMESPACES = {"ledger": "ledger", "conveyor": "conveyor", "raft-kv": "raft-kv",
              "data": "data", "hello": "hello"}


@dataclass
class Event:
    t: float
    cloud: str
    source: str  # k8s, change, log, router, collector
    service: str
    component: str
    kind: str  # e.g. BackOff, new-replicaset, traffic-moved, log:error
    detail: str = ""
    count: int = 1


@dataclass
class Series:
    name: str
    cloud: str
    service: str
    component: str
    points: list[tuple[float, float]]
    labels: dict = field(default_factory=dict)


@dataclass
class Signals:
    run_id: str
    start: float
    end: float
    events: list[Event] = field(default_factory=list)
    series: list[Series] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # collectors that failed, and why

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Signals:
        return cls(
            run_id=d["run_id"], start=d["start"], end=d["end"],
            events=[Event(**e) for e in d["events"]],
            series=[Series(**{**s, "points": [tuple(p) for p in s["points"]]}) for s in d["series"]],
            errors=d.get("errors", []),
        )


def workload_of(pod: str) -> str:
    """ledger-6f97d87c97-55jdx -> ledger, raft-kv-0 -> raft-kv-0.

    Deployment pods carry two generated suffixes; statefulset pods keep
    their ordinal, because which node of a cluster broke matters."""
    parts = pod.split("-")
    if len(parts) >= 3 and len(parts[-1]) == 5 and 8 <= len(parts[-2]) <= 10:
        return "-".join(parts[:-2])
    return pod
