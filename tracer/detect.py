"""Detection: out of everything collected, what changed, and when.

tracer is never told when the fault went in. In a real incident nobody
hands you that, and a detector that peeked at it would look much better
than it is. Instead:

  - every metric series gets a change point: the split that best separates
    "before" from "after". If the shift is big against the series' own
    noise and big enough to matter, it's an anomaly, and the split is its
    onset
  - a series that stops reporting is an anomaly too: a hung process can't
    be scraped, so its metrics just end
  - events and log templates are anomalies when they are new, or much more
    frequent than in the early part of the window
  - changes (rollouts, config edits, deletions) are always kept: they are
    the most common cause of incidents, symptom or not
  - an edge in the service map that the network allowed before and blocks
    now, and a cloud that stops answering, are anomalies by definition

The users' side (the synthetic traffic) is treated like any other series,
but marked user facing: that's what decides whether there is an incident
at all, and roughly when it started.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from statistics import fmean, pstdev

from tracer.load import Result
from tracer.signals.logs import template
from tracer.signals.model import Signals
from tracer.topology import Topology

# per metric: which way is bad (+1 up, -1 down, 0 either), the smallest
# absolute change worth a look, and the smallest relative change
RULES: dict[str, tuple[int, float, float]] = {
    "requests": (-1, 0.2, 0.3),  # more traffic isn't a fault; traffic not arriving is
    "error_ratio": (1, 0.02, 0.0),
    "p95_seconds": (1, 0.1, 0.5),
    "scrape_up": (-1, 0.5, 0.0),
    "cpu_throttled": (1, 0.15, 0.0),
    "cpu_cores": (0, 0.05, 0.5),
    "memory_bytes": (0, 16e6, 0.3),
    "oom_events": (1, 0.5, 0.0),
    "raft_leader": (0, 0.5, 0.0),
    "raft_commits": (-1, 0.5, 0.5),
    "raft_elections": (1, 0.5, 0.0),
    "queue_depth": (1, 5, 0.5),
    "queue_lag_seconds": (1, 10, 0.5),
    "outbox_unpublished": (1, 5, 0.5),
    "db_pool_pending": (1, 1, 0.0),
    "app_5xx": (1, 0.05, 0.0),
    # the users' view
    "user_error_rate": (1, 0.05, 0.0),
    "user_latency_ms": (1, 150, 1.0),
    "user_feed_behind": (1, 3, 0.0),
}
Z = 4.0  # how many baseline standard deviations count as a real shift
EARLY = 0.4  # events and logs are compared against the first part of the window


@dataclass
class Anomaly:
    t: float  # onset
    cloud: str
    service: str
    component: str
    signal: str  # metric name, event kind, change kind
    source: str  # metric, user, event, log, change, router, network
    detail: str
    score: float  # how far out of line; 0 for changes, which aren't graded on size
    user_facing: bool = False


@dataclass
class Detection:
    run_id: str
    onset: float | None  # when users started to notice, if they did
    anomalies: list[Anomaly] = field(default_factory=list)

    def symptoms(self) -> list[Anomaly]:
        return [a for a in self.anomalies if a.user_facing]

    def to_dict(self) -> dict:
        return {"run_id": self.run_id, "onset": self.onset,
                "anomalies": [asdict(a) for a in self.anomalies]}

    @classmethod
    def from_dict(cls, d: dict) -> Detection:
        return cls(d["run_id"], d["onset"], [Anomaly(**a) for a in d["anomalies"]])


# --- metrics ---

def change_point(values: list[float], min_seg: int = 3) -> tuple[int, float, float, float] | None:
    """The split that best separates two levels: (index, mean before, mean
    after, spread before). The usual weighting, |shift| * sqrt(k(n-k)/n),
    stops a lone spike at either end from winning."""
    n = len(values)
    if n < 2 * min_seg:
        return None
    best = None
    for k in range(min_seg, n - min_seg + 1):
        a, b = values[:k], values[k:]
        stat = abs(fmean(b) - fmean(a)) * math.sqrt(k * (n - k) / n)
        if best is None or stat > best[0]:
            best = (stat, k)
    k = best[1]
    return k, fmean(values[:k]), fmean(values[k:]), pstdev(values[:k])


def bump(values: list[float], min_len: int = 2) -> tuple[int, int, float, float, float] | None:
    """The stretch that stands out most from the rest of the series and then
    ends: (start, end, mean inside, mean outside, spread outside). A hung pod
    that kubernetes restarts gives a dip like this, not a step."""
    n = len(values)
    best = None
    for i in range(1, n - min_len + 1):  # needs at least one normal point first
        for j in range(i + min_len, n + 1):
            inside = values[i:j]
            outside = values[:i] + values[j:]
            if len(outside) < 3:
                continue
            length = j - i
            stat = abs(fmean(inside) - fmean(outside)) * math.sqrt(length * (n - length) / n)
            if best is None or stat > best[0]:
                best = (stat, i, j)
    if best is None:
        return None
    _, i, j = best
    outside = values[:i] + values[j:]
    return i, j, fmean(values[i:j]), fmean(outside), pstdev(outside)


def series_anomaly(name: str, points: list[tuple[float, float]], end: float, step: float = 15,
                   start: float | None = None) -> tuple[float, str, float] | None:
    """(onset, description, score) when a series shifted or went silent."""
    direction, floor_abs, floor_rel = RULES.get(name, (0, 0.0, 0.5))
    pts = [(t, v) for t, v in points if not math.isnan(v) and not math.isinf(v)]
    if len(pts) < 4:
        return None
    last_t = pts[-1][0]
    # it reported for a while and then stopped: a hung or dead target
    if end - last_t > 4 * step and len(pts) >= 6:
        return last_t, f"stopped reporting (last value {pts[-1][1]:.3g})", Z * 2
    # it only exists since part way through: cpu throttling has no series at
    # all until a quota bites, a new pod's metrics start when it does
    first_t = pts[0][0]
    if direction > 0 and start is not None and first_t - start > 4 * step:
        level = fmean(v for _, v in pts)
        if level >= floor_abs and level > 0:
            return first_t, f"appeared at {level:.3g}", Z * 2
    values = [v for _, v in pts]

    def graded(before: float, after: float, spread: float) -> float | None:
        shift = after - before
        if direction and math.copysign(1, shift) != direction:
            return None
        if abs(shift) < floor_abs or abs(shift) < floor_rel * abs(before):
            return None
        score = abs(shift) / max(spread, floor_rel * abs(before), 1e-9)
        return score if score >= Z else None

    found = []
    cp = change_point(values)
    if cp:
        k, before, after, spread = cp
        if (score := graded(before, after, spread)) is not None:
            word = "rose" if after > before else "fell"
            found.append((score, pts[k][0], f"{word} from {before:.3g} to {after:.3g}"))
    b = bump(values)
    if b and b[1] < len(values):  # it came back; a bump that runs to the end is a step
        i, j, inside, outside, spread = b
        # every point in the stretch has to be out of line, not just its average
        need = max(floor_abs, abs(inside - outside) / 2)
        if not all(abs(v - outside) >= need for v in values[i:j]):
            b = None
    if b and b[1] < len(values):
        i, j, inside, outside, spread = b
        if (score := graded(outside, inside, spread)) is not None:
            word = "rose" if inside > outside else "fell"
            secs = pts[j][0] - pts[i][0]
            found.append((score, pts[i][0],
                          f"{word} from {outside:.3g} to {inside:.3g} for {secs:.0f}s, then recovered"))
    if not found:
        return None
    score, t, detail = max(found)
    return t, detail, round(min(score, 100.0), 1)


def from_series(sig: Signals) -> list[Anomaly]:
    out = []
    for s in sig.series:
        hit = series_anomaly(s.name, s.points, sig.end, start=sig.start)
        if hit:
            t, detail, score = hit
            out.append(Anomaly(t, s.cloud, s.service, s.component, s.name, "metric",
                               detail, score, user_facing=s.component.startswith("ingress/")))
    return out


# --- the users' view ---

def user_series(results: list[Result], bucket: float = 15) -> dict[tuple, list]:
    """Per (service, op): error rate and median latency per bucket, plus how
    far behind the activity feed is."""
    groups: dict[tuple, dict[int, list[Result]]] = defaultdict(lambda: defaultdict(list))
    for r in results:
        groups[(r.service, r.op.split(":")[0])][int(r.t // bucket)].append(r)
    out = {}
    for (service, op), buckets in groups.items():
        times = sorted(buckets)
        if op == "behind":
            out[(service, op, "user_feed_behind")] = [
                (b * bucket, fmean(float(r.op.split(":")[1]) for r in buckets[b])) for b in times]
            continue
        out[(service, op, "user_error_rate")] = [
            (b * bucket, sum(1 for r in buckets[b] if r.status == 0 or r.status >= 500)
             / len(buckets[b])) for b in times]
        out[(service, op, "user_latency_ms")] = [
            (b * bucket, sorted(r.ms for r in buckets[b])[len(buckets[b]) // 2]) for b in times]
    return out


def from_users(results: list[Result], end: float, cloud: str) -> list[Anomaly]:
    out = []
    last = max(r.t for r in results)
    for (service, op, name), points in user_series(results).items():
        # requests are always being made, so only the feed's "behind" count
        # can go quiet: it stops when the feed itself stops answering
        quiet_check = last if name == "user_feed_behind" else points[-1][0]
        hit = series_anomaly(name, points, quiet_check)
        if hit:
            t, detail, score = hit
            out.append(Anomaly(t, cloud, service, f"users/{op}", name, "user",
                               f"{service} {op}: {detail}", score, user_facing=True))
    return out


# --- events, logs, changes ---

def from_events(sig: Signals) -> list[Anomaly]:
    early = sig.start + EARLY * (sig.end - sig.start)
    out = []
    groups: dict[tuple, list] = defaultdict(list)
    for e in sig.events:
        if e.source in ("change", "router", "collector"):
            source = "network" if e.kind == "cloud-unreachable" else e.source
            out.append(Anomaly(e.t, e.cloud, e.service, e.component, e.kind, source,
                               e.detail, 0.0 if e.source == "change" else Z * 2))
            continue
        # template again: runs saved by an older collector have raw lines
        key = template(e.detail) if e.source == "log" else ""
        groups[(e.source, e.cloud, e.service, e.component, e.kind, key)].append(e)
    for (source, cloud, service, component, kind, key), evs in groups.items():
        before = sum(e.count for e in evs if e.t < early)
        after = [e for e in evs if e.t >= early]
        n_after = sum(e.count for e in after)
        if not after:
            continue
        # per second, so a short "after" isn't penalised against a long "before"
        rate_before = before / max(early - sig.start, 1)
        rate_after = n_after / max(sig.end - early, 1)
        # kubernetes events were already judged against the snapshot taken
        # before the fault when they were collected; logs have no such snapshot
        if source == "log" and before and rate_after < 5 * rate_before:
            continue  # it was already happening this often
        first = min(after, key=lambda e: e.t)
        score = min(Z * 2 if not before else rate_after / max(rate_before, 1e-9), 100.0)
        detail = key if source == "log" else first.detail
        out.append(Anomaly(first.t, cloud, service, component, kind, source,
                           f"{detail} (x{n_after})", round(score, 1)))
    return out


def from_topology(before: Topology | None, now: Topology | None) -> list[Anomaly]:
    if before is None or now is None:
        return []
    was = {(e.src, e.dst, e.port) for e in before.edges if e.allowed}
    return [Anomaly(0.0, now.cloud, now.nodes[e.src].service, e.src, "edge-blocked", "network",
                    f"{e.src} -> {e.dst}:{e.port} ({e.via}) is blocked by network policy now",
                    Z * 2) for e in now.blocked() if (e.src, e.dst, e.port) in was]


# --- all together ---

def detect(sig: Signals, users: list[Result] | None = None,
           topologies: dict[str, tuple[Topology | None, Topology | None]] | None = None,
           user_cloud: str = "aws") -> Detection:
    anomalies = from_series(sig) + from_events(sig)
    if users:
        anomalies += from_users(users, sig.end, user_cloud)
    for before, now in (topologies or {}).values():
        for a in from_topology(before, now):
            a.t = sig.end  # seen at collection; a policy change leaves no time of its own
            anomalies.append(a)
    anomalies.sort(key=lambda a: a.t)
    # users "noticed" when their requests started failing. slowness and a
    # lagging feed count only when nothing failed: they wobble on their own,
    # especially while the traffic is warming up
    errors = [a.t for a in anomalies if a.user_facing
              and a.signal in ("user_error_rate", "error_ratio")]
    user = errors or [a.t for a in anomalies if a.user_facing]
    return Detection(sig.run_id, min(user) if user else None, anomalies)


def load_run(run_dir: Path, user_cloud: str = "aws") -> Detection:
    from tracer.load import load_results
    from tracer.signals.collect import load

    sig = load(run_dir / "signals.json")
    topos = {}
    for cloud in ("aws", "gcp"):
        paths = [run_dir / f"topology-before-{cloud}.json", run_dir / f"topology-{cloud}.json"]
        loaded = [Topology.from_dict(json.loads(p.read_text())) if p.exists() else None
                  for p in paths]
        topos[cloud] = tuple(loaded)
    return detect(sig, load_results(run_dir / "traffic.jsonl"), topos, user_cloud)


def save(d: Detection, path: Path) -> None:
    path.write_text(json.dumps(d.to_dict()))
