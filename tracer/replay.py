"""How soon would tracer have known? Replays a recorded incident as if
tracer were watching live: at every step it only sees what had happened by
then (metric points, events, log lines, user requests up to that moment)
and ranks again. The answer that matters is when its first suspect became
the real cause and stayed that way.

One thing it can't replay: the service map during the fault is only known
at collection time, so a blocked connection only counts at the end of the
window. That makes network faults look slower here than they would be live.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass

from tracer import detect, rank
from tracer.load import load_results
from tracer.signals.collect import load


@dataclass
class Replay:
    run_id: str
    steps: list[tuple[float, str, bool]]  # (seconds from users noticing, answer, right)
    first_right: float | None  # first moment the top answer was right and stayed right
    reference: str  # what the times are measured from


def truncate(sig, cut: float):
    s = copy.copy(sig)
    s.end = cut
    s.events = [e for e in sig.events if e.t <= cut]
    s.series = []
    for x in sig.series:
        pts = [p for p in x.points if p[0] <= cut]
        if pts:
            y = copy.copy(x)
            y.points = pts
            s.series.append(y)
    return s


def replay(run, run_dir, step: float = 15, lead: float = 60) -> Replay:
    sig = load(run_dir / "signals.json")
    users = load_results(run_dir / "traffic.jsonl")
    before = {c: rank.load_topology(run_dir, c) for c in ("aws", "gcp")}
    full = {c: (before[c], None) for c in before}
    now = {}
    for c in ("aws", "gcp"):
        p = run_dir / f"topology-{c}.json"
        if p.exists():
            import json

            from tracer.topology import Topology
            now[c] = (before[c], Topology.from_dict(json.loads(p.read_text())))
        else:
            now[c] = (before[c], None)
    d_full = detect.detect(sig, users, now, run.cloud)
    ref = d_full.onset if d_full.onset is not None else (
        d_full.anomalies[0].t if d_full.anomalies else sig.start)
    replicas = rank.replicas_from(sig.series)
    steps = []
    cut = max(ref - lead, sig.start + 60)
    while True:
        last = cut >= sig.end
        cut = min(cut, sig.end)
        # the last step sees everything collected, including what collection
        # itself found a moment after the window closed (a deleted policy)
        s = sig if last else truncate(sig, cut)
        u = users if last else [r for r in users if r.t <= cut]
        d = detect.detect(s, u, now if last else full, run.cloud)
        cands = rank.rank(d, before, replicas)
        top = cands[0] if cands else None
        right = bool(top and rank.matches(top, run.truth, run.cloud))
        steps.append((round(cut - ref), f"{top.name}/{top.kind}" if top else "-", right))
        if last:
            break
        cut += step
    first = None
    for i, (t, _, ok) in enumerate(steps):
        if ok and all(x[2] for x in steps[i:]):
            first = t
            break
    return Replay(run.id, steps, first,
                  "users noticing" if d_full.onset is not None else "the first anomaly")
