"""The faults tracer is tested against, each one a thing that really takes
services down in production.

Every entry is a function so each run gets fresh steps: a step keeps the
copy of what it changed, and two runs must never share one.
"""

from __future__ import annotations

from collections.abc import Callable

from tracer.faults.base import (
    Delete,
    Fault,
    Freeze,
    Patch,
    PauseCloud,
    PauseSelfHeal,
    ScaleZero,
    Truth,
)


def _container(i: int = 0) -> str:
    return f"/spec/template/spec/containers/{i}"


def bad_release() -> Fault:
    # a new conveyor api fails a share of requests while its health checks
    # pass, and ships without the canary analysis that would have caught it
    return Fault(
        name="bad-release",
        summary="conveyor api ships a version that fails 40% of requests, no canary analysis",
        truth=Truth("conveyor", "conveyor-api", "bad_release"),
        steps=[
            PauseSelfHeal("conveyor"),
            Patch("conveyor", "rollout/conveyor-api", [
                {"op": "remove", "path": "/spec/strategy/canary/analysis"},
                {"op": "add", "path": f"{_container()}/env/-",
                 "value": {"name": "CONVEYOR_FAULT_RATE", "value": "0.4"}},
            ]),
        ],
    )


def bad_config() -> Fault:
    # a deploy with the wrong database password: new pods never get ready,
    # the rollout sits stuck while the old pods carry on
    return Fault(
        name="bad-config",
        summary="ledger deploy with a wrong database password, rollout stuck",
        truth=Truth("ledger", "ledger", "bad_config"),
        steps=[
            PauseSelfHeal("payments-ledger"),
            Patch("ledger", "deployment/ledger", [
                {"op": "add", "path": f"{_container()}/env/-",
                 "value": {"name": "SPRING_DATASOURCE_PASSWORD", "value": "not-the-password"}},
            ]),
        ],
    )


def image_pull() -> Fault:
    return Fault(
        name="image-pull",
        summary="raft-kv rolls to an image tag that doesn't exist",
        truth=Truth("raft-kv", "raft-kv", "image_pull"),
        steps=[
            PauseSelfHeal("raft-kv"),
            Patch("raft-kv", "statefulset/raft-kv", [
                {"op": "replace", "path": f"{_container()}/image",
                 "value": "ghcr.io/sakshi3027/raft-kv:sha-doesnotexist"},
            ]),
        ],
    )


def oom() -> Fault:
    return Fault(
        name="oom",
        summary="conveyor workers get a memory limit they can't start under",
        truth=Truth("conveyor", "conveyor-worker", "oom"),
        steps=[
            PauseSelfHeal("conveyor"),
            Patch("conveyor", "deployment/conveyor-worker", [
                {"op": "add", "path": f"{_container()}/resources/requests/memory", "value": "8Mi"},
                {"op": "add", "path": f"{_container()}/resources/limits/memory", "value": "8Mi"},
            ]),
        ],
    )


def cpu_throttle() -> Fault:
    return Fault(
        name="cpu-throttle",
        summary="ledger squeezed to a sliver of a cpu, slow rather than down",
        truth=Truth("ledger", "ledger", "cpu_throttle"),
        steps=[
            PauseSelfHeal("payments-ledger"),
            Patch("ledger", "deployment/ledger", [
                {"op": "add", "path": f"{_container()}/resources/requests/cpu", "value": "20m"},
                {"op": "add", "path": f"{_container()}/resources/limits/cpu", "value": "20m"},
            ]),
        ],
    )


def db_freeze() -> Fault:
    # conveyor's postgres hangs. the pod stays Running and accepts
    # connections, so nothing in kubernetes looks wrong
    return Fault(
        name="db-freeze",
        summary="the postgres behind conveyor stops answering but stays Running",
        truth=Truth("conveyor", "postgres", "frozen"),
        steps=[Freeze("data", "postgres-0", "postgres")],
    )


def network_cut() -> Fault:
    # someone tightens a network policy and conveyor loses its database
    return Fault(
        name="network-cut",
        summary="conveyor's network policy to its database is removed",
        truth=Truth("conveyor", "netpol/conveyor", "network_cut"),
        steps=[Delete("conveyor", "networkpolicy/allow-own-env-data")],
    )


def kafka_down() -> Fault:
    # the ledger keeps taking transfers (the outbox holds the events), but
    # the activity feed stops moving
    return Fault(
        name="kafka-down",
        summary="kafka goes away; the ledger's activity feed stalls",
        truth=Truth("ledger", "kafka", "down"),
        steps=[ScaleZero("data", "statefulset/kafka")],
    )


def raft_node_freeze() -> Fault:
    return Fault(
        name="raft-node-freeze",
        summary="one raft-kv node hangs; the cluster keeps quorum",
        truth=Truth("raft-kv", "raft-kv-0", "frozen"),
        steps=[Freeze("raft-kv", "raft-kv-0", "raft-kv")],
    )


def cloud_down() -> Fault:
    return Fault(
        name="cloud-down",
        summary="the whole cloud stops answering",
        truth=Truth("all", "cloud", "down"),
        steps=[PauseCloud()],
    )


CATALOG: dict[str, Callable[[], Fault]] = {
    f().name: f
    for f in (bad_release, bad_config, image_pull, oom, cpu_throttle,
              db_freeze, network_cut, kafka_down, raft_node_freeze, cloud_down)
}


def get(name: str) -> Fault:
    try:
        return CATALOG[name]()
    except KeyError:
        raise KeyError(f"no fault called {name!r}; have {', '.join(CATALOG)}") from None
