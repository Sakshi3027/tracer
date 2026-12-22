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


def load(path: Path) -> Signals:
    return Signals.from_dict(json.loads(path.read_text()))
