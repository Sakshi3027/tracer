"""Synthetic users. An outage only shows up in the request metrics if someone
is making requests, so every run keeps a small, steady load on each service
through the ingress, the same way real users reach it.

Every request is written down (time, service, status, latency). That file is
the users' side of the incident: what tracer is trying to explain.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

HOSTS = {
    "ledger": "ledger.orbit.local",
    "activity": "activity.orbit.local",
    "conveyor": "conveyor.orbit.local",
    "hello": "hello.orbit.local",
}


@dataclass
class Result:
    t: float
    service: str
    op: str
    status: int  # 0 = no response at all
    ms: float


def call(base: str, host: str, method: str, path: str, body: dict | None = None,
         headers: dict | None = None, timeout: float = 5) -> tuple[int, dict | None, float]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Host", host)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            status = r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return 0, None, (time.monotonic() - start) * 1000
    ms = (time.monotonic() - start) * 1000
    try:
        return status, json.loads(raw) if raw else None, ms
    except ValueError:
        return status, None, ms


class LedgerUser:
    """Moves a little money between two accounts and reads the balance and
    the activity feed, which trails the ledger through kafka."""

    def __init__(self, base: str, api_key: str, bank: str, alice: str):
        self.base, self.key, self.bank, self.alice = base, api_key, bank, alice
        self.sent = 0

    def steps(self):
        auth = {"Authorization": f"Bearer {self.key}"}
        status, _, ms = call(self.base, HOSTS["ledger"], "POST", "/transfers", {
            "from": self.bank, "to": self.alice, "amount": 1, "currency": "USD",
        }, {**auth, "Idempotency-Key": uuid.uuid4().hex})
        if status in (200, 201):
            self.sent += 1
        yield "ledger", "transfer", status, ms
        status, _, ms = call(self.base, HOSTS["ledger"], "GET", f"/accounts/{self.alice}",
                             headers=auth)
        yield "ledger", "balance", status, ms

    def feed_reader(self) -> ActivityReader:
        return ActivityReader(self)


    @classmethod
    def setup(cls, base: str, admin_token: str, cloud: str = "aws", kubeconfig=None) -> LedgerUser:
        # the admin api isn't on the ingress, so make the tenant through a port forward
        cmd = ["kubectl", "--context", f"orbit-{cloud}", "-n", "ledger", "port-forward",
               "svc/ledger", "18199:80"]
        if kubeconfig:
            cmd[1:1] = ["--kubeconfig", kubeconfig]
        pf = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(30):
                status, tenant, _ = call("http://localhost:18199", "localhost", "POST",
                                         "/admin/tenants", {"name": f"tracer-{uuid.uuid4().hex[:6]}"},
                                         {"Authorization": f"Bearer {admin_token}"})
                if status in (200, 201):
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError("could not create a ledger tenant")
        finally:
            pf.terminate()
        auth = {"Authorization": f"Bearer {tenant['apiKey']}"}
        ids = []
        for name, kind in (("bank", "SYSTEM"), ("alice", None)):
            body = {"name": name, "currency": "USD"} | ({"type": kind} if kind else {})
            status, acc, _ = call(base, HOSTS["ledger"], "POST", "/accounts", body, auth)
            if status not in (200, 201):
                raise RuntimeError(f"could not create the {name} account: {status}")
            ids.append(acc["id"])
        return cls(base, tenant["apiKey"], *ids)


class ActivityReader:
    """Reads the activity feed on its own thread, so a slow feed doesn't
    slow the transfers down and hide what the ledger itself is doing."""

    def __init__(self, ledger: LedgerUser):
        self.ledger = ledger

    def steps(self):
        status, body, ms = call(self.ledger.base, HOSTS["activity"], "GET",
                                f"/accounts/{self.ledger.alice}/activity?limit=1")
        yield "activity", "feed", status, ms
        if body and "entries" in body:
            # how many transfers the feed hasn't seen yet: kafka trouble shows here first
            yield "activity", f"behind:{max(self.ledger.sent - body['entries'], 0)}", status, 0.0


class ConveyorUser:
    def __init__(self, base: str):
        self.base = base

    def steps(self):
        status, _, ms = call(self.base, HOSTS["conveyor"], "POST", "/jobs",
                             {"kind": "noop", "queue": "default"})
        yield "conveyor", "enqueue", status, ms
        status, _, ms = call(self.base, HOSTS["conveyor"], "GET", "/jobs?limit=5")
        yield "conveyor", "list", status, ms


class HelloUser:
    def __init__(self, base: str):
        self.base = base

    def steps(self):
        status, _, ms = call(self.base, HOSTS["hello"], "GET", "/")
        yield "hello", "get", status, ms


class Traffic:
    """Runs each user on its own thread, about once a second, until stopped."""

    def __init__(self, users, out: Path, period: float = 1.0):
        self.users, self.out, self.period = users, out, period
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    def _loop(self, user):
        while not self._stop.is_set():
            start = time.monotonic()
            for service, op, status, ms in user.steps():
                self._write(Result(time.time(), service, op, status, round(ms, 1)))
            self._stop.wait(max(self.period - (time.monotonic() - start), 0.05))

    def _write(self, r: Result):
        with self._lock, self.out.open("a") as f:
            f.write(json.dumps(r.__dict__) + "\n")

    def start(self):
        self.out.parent.mkdir(parents=True, exist_ok=True)
        for u in self.users:
            t = threading.Thread(target=self._loop, args=(u,), daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def stop(self):
        self._stop.set()
        for t in self._threads:
            t.join(timeout=10)
        for u in self.users:
            if hasattr(u, "close"):
                u.close()


def load_results(path: Path) -> list[Result]:
    if not path.exists():
        return []
    return [Result(**json.loads(line)) for line in path.read_text().splitlines() if line]
