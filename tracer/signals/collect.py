"""Gather every signal for one window, from both clouds.

Each collector runs on its own: if one fails (a cloud that doesn't answer,
a crd that isn't installed) the others still run, and the failure is kept,
because a cloud that can't be asked anything is a signal too.
"""

from __future__ import annotations

import json
from pathlib import Path

from tracer.signals import changes, kube_events, logs, prometheus, router
from tracer.signals.model import Event, Signals

CLOUDS = ("aws", "gcp")


def reachable(kube, cloud: str) -> bool:
    try:
        kube.kubectl(cloud, "get", "--raw", "/readyz", "--request-timeout=5s")
        return True
    except Exception:  # noqa: BLE001
        return False


def collect(kube, run_id: str, start: float, end: float, baselines: dict | None = None,
            router_log: Path | None = None, event_baselines: dict | None = None) -> Signals:
    sig = Signals(run_id, start, end)
    for cloud in CLOUDS:
        if not reachable(kube, cloud):
            sig.events.append(Event(end, cloud, "collector", "all", f"cloud/{cloud}",
                                    "cloud-unreachable", f"the {cloud} api server didn't answer"))
            continue
        jobs = {
            "metrics": lambda c=cloud: sig.series.extend(prometheus.collect(kube, c, start, end)),
            "events": lambda c=cloud: sig.events.extend(
                kube_events.collect(kube, c, start, end, (event_baselines or {}).get(c))),
            "changes": lambda c=cloud: sig.events.extend(
                changes.collect(kube, c, start, end, (baselines or {}).get(c))),
            "logs": lambda c=cloud: sig.events.extend(logs.collect(kube, c, start, end)),
        }
        for name, job in jobs.items():
            try:
                job()
            except Exception as e:  # noqa: BLE001
                sig.errors.append(f"{cloud}/{name}: {e}"[:300])
    if router_log:
        sig.events.extend(router.collect(router_log, start, end))
    sig.events.sort(key=lambda e: e.t)
    return sig


def save(sig: Signals, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sig.to_dict()))


FRONT_DOOR = ("requests", "error_ratio", "p95_seconds")


def repair_names(sig: Signals) -> Signals:
    """Runs collected between two versions named their front door series
    after the host instead of the metric. The collector always writes the
    three in the same order, so the names can be put back: per entry point,
    requests, then the error ratio (which never goes above 1), then p95."""
    seen: dict[tuple[str, str], list] = {}
    for s in sig.series:
        if s.name.endswith(".orbit.local"):
            seen.setdefault((s.cloud, s.component), []).append(s)
    for group in seen.values():
        names = list(FRONT_DOOR)
        for s in group:
            name = names.pop(0) if names else "p95_seconds"
            if name == "error_ratio" and any(v > 1.0001 for _, v in s.points):
                name = names.pop(0) if names else "p95_seconds"  # no error ratio for this one
            s.name = name
    return sig


def load(path: Path) -> Signals:
    return repair_names(Signals.from_dict(json.loads(path.read_text())))
