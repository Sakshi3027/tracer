"""A run is one injected fault: what broke, where, and when.

Runs are appended to runs/runs.jsonl. Later phases collect signals for each
run's time window, and the evaluation grades tracer's answer against the
truth recorded here.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from tracer.faults import Fault
from tracer.kube import Kube


@dataclass
class Run:
    fault: str
    cloud: str
    truth: dict
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    injected_at: float = 0.0
    reverted_at: float = 0.0
    revert_errors: list[str] = field(default_factory=list)


def execute(fault: Fault, kube: Kube, cloud: str, hold: float,
            log: Path = Path("runs/runs.jsonl"), sleep=time.sleep, clock=time.time,
            before=None, broken=None) -> Run:
    """Inject, hold, revert, and record. The revert always runs, even if the
    hold is interrupted, so ctrl-c never leaves a cluster broken.

    before(run) runs just ahead of the inject, broken(run) at the end of the
    hold while the fault is still in, which is when someone on call would be
    looking."""
    run = Run(fault=fault.name, cloud=cloud, truth=fault.truth.as_dict())
    if before:
        before(run)
    fault.inject(kube, cloud)
    run.injected_at = clock()
    try:
        sleep(hold)
        if broken:
            broken(run)
    finally:
        run.revert_errors = fault.revert(kube, cloud)
        run.reverted_at = clock()
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(json.dumps(asdict(run)) + "\n")
    return run


def load(log: Path = Path("runs/runs.jsonl")) -> list[Run]:
    if not log.exists():
        return []
    return [Run(**json.loads(line)) for line in log.read_text().splitlines() if line.strip()]
