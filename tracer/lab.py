"""Keeping the orbitops lab fit between experiments.

Every run has to start from a healthy platform, or its signals carry the
last run's leftovers. That means: every argo app synced and healthy, the
conveyor rollout settled, both front doors answering, and the ledger's
database with aws as primary and gcp following. A cloud-down run leaves the
ledger promoted in gcp (orbitops' failover doing its job), so the lab puts
it back with orbitops' own scripts, the same way a person would.
"""

from __future__ import annotations

import os
import subprocess
import time
import urllib.request
from pathlib import Path

ORBITOPS = Path(os.environ.get("TRACER_ORBITOPS", Path.home() / "orbitops"))


def _sh(cmd: list[str], timeout: int = 900) -> tuple[int, str]:
    p = subprocess.run(cmd, cwd=ORBITOPS, capture_output=True, text=True, timeout=timeout,
                       check=False)
    return p.returncode, (p.stdout + p.stderr).strip()


def answering(host: str, path: str, base: str = "http://localhost:8081") -> bool:
    req = urllib.request.Request(base + path, headers={"Host": host})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def ledger_state() -> dict[str, str]:
    """{"aws": "primary", "gcp": "standby"} when all is well."""
    _, out = _sh(["./scripts/ledger-db.sh", "status"], 120)
    state = {}
    for line in out.splitlines():
        cloud, _, rest = line.partition(":")
        if cloud in ("aws", "gcp"):
            words = rest.replace(",", " ").split()
            state[cloud] = words[0] if words else "?"
    return state


def repair_ledger(log=print) -> None:
    """Back to aws primary, gcp standby, router released."""
    state = ledger_state()
    if state.get("aws") == "primary" and state.get("gcp") == "standby":
        return
    log(f"ledger is {state}, putting it back")
    if state.get("gcp") == "primary":
        _sh(["./scripts/ledger-db.sh", "reseed", "aws"])
        _sh(["./scripts/ledger-db.sh", "switchover", "aws"])
    elif state.get("aws") == "primary":
        _sh(["./scripts/ledger-db.sh", "reseed", "gcp"])
    try:
        urllib.request.urlopen(urllib.request.Request(
            "http://localhost:9101/release?host=ledger.orbit.local", method="POST"), timeout=5)
    except Exception:  # noqa: BLE001  (no router running is fine)
        pass


def ready(log=print, timeout: float = 900) -> bool:
    """Wait until the lab is fit for the next run."""
    deadline = time.time() + timeout
    _sh(["./scripts/wait-healthy.sh", str(int(timeout))], int(timeout) + 30)
    repair_ledger(log)
    while time.time() < deadline:
        code, phase = _sh(["kubectl", "--context", "orbit-aws", "-n", "conveyor", "get",
                           "rollout", "conveyor-api", "-o", "jsonpath={.status.phase}"], 30)
        if (phase == "Healthy"
                and answering("ledger.orbit.local", "/actuator/health/readiness")
                and answering("conveyor.orbit.local", "/health")
                and ledger_state() == {"aws": "primary", "gcp": "standby"}):
            return True
        time.sleep(10)
    return False
