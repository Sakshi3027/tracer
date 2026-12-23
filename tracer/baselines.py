"""Simple strategies to beat. A ranker is only worth its complexity if it
does better than the obvious things a tired engineer would try first:

  - earliest: blame whatever went wrong first
  - loudest: blame whatever has the most anomalies
  - last change: blame the most recent change before users noticed (the
    classic "what did we deploy?"), or the earliest anomaly if nothing changed

They see exactly the same suspects as the ranker, with the same names, so the
only difference is how they choose.
"""

from __future__ import annotations

from tracer.detect import Detection
from tracer.rank import group


def suspects(detection: Detection, workloads: set[str], replicas: dict[str, int]):
    return group(detection, workloads, replicas)


def earliest(groups) -> tuple[str, str] | None:
    if not groups:
        return None
    return min(groups, key=lambda k: min(a.t for a in groups[k]))


def loudest(groups) -> tuple[str, str] | None:
    if not groups:
        return None
    return max(groups, key=lambda k: (len(groups[k]), -min(a.t for a in groups[k])))


def last_change(groups, onset: float | None) -> tuple[str, str] | None:
    changes = [(a.t, k) for k, anoms in groups.items() for a in anoms
               if a.source == "change" and (onset is None or a.t <= onset + 30)]
    if changes:
        return max(changes)[1]
    return earliest(groups)


def all_baselines(detection: Detection, workloads: set[str], replicas: dict[str, int]
                  ) -> dict[str, tuple[str, str] | None]:
    groups = suspects(detection, workloads, replicas)
    return {"earliest": earliest(groups), "loudest": loudest(groups),
            "last change": last_change(groups, detection.onset)}
