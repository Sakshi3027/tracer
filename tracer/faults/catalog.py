"""The faults tracer is tested against, each one a thing that really takes
services down in production.

Every entry is a function so each run gets fresh steps: a step keeps the
copy of what it changed, and two runs must never share one.
"""

from __future__ import annotations

from collections.abc import Callable

from tracer.faults.base import (
    Delete,
    Exec,
    Fault,
    Freeze,
    Patch,
    PauseCloud,
    PauseSelfHeal,
    ScaleZero,
    Stall,
    Throttle,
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
        summary="ledger deploy with a wrong database password; stuck, old pods keep serving",
        truth=Truth("ledger", "ledger", "bad_config"),
        steps=[
            PauseSelfHeal("payments-ledger"),
            Patch("ledger", "deployment/ledger", [
                {"op": "add", "path": f"{_container()}/env/-",
                 "value": {"name": "SPRING_DATASOURCE_PASSWORD", "value": "not-the-password"}},
            ]),
        ],
    )


def quorum_loss() -> Fault:
    # two of three raft-kv nodes hang. the last one can't win an election or
    # commit a write on its own. (a bad image tag would be the classic
    # version of this, but the orbitops admission policy refuses any image
    # ci didn't sign, so that one never gets as far as an outage)
    return Fault(
        name="quorum-loss",
        summary="two of three raft-kv nodes hang; writes stop",
        truth=Truth("raft-kv", "raft-kv", "quorum_loss"),
        steps=[
            Freeze("raft-kv", "raft-kv-0", "raft-kv"),
            Freeze("raft-kv", "raft-kv-1", "raft-kv"),
        ],
    )


def oom() -> Fault:
    # a release lowers the activity service's memory limit below what its jvm
    # needs, and replaces every pod at once instead of rolling, so there is no
    # old pod left to carry the traffic
    return Fault(
        name="oom",
        summary="ledger activity gets a memory limit its jvm can't fit in, all pods at once",
        truth=Truth("ledger", "ledger-activity", "oom"),
        steps=[
            PauseSelfHeal("payments-ledger"),
            Patch("ledger", "deployment/ledger-activity", [
                {"op": "add", "path": "/spec/strategy", "value": {"type": "Recreate"}},
                {"op": "add", "path": f"{_container()}/resources/requests/memory", "value": "96Mi"},
                {"op": "add", "path": f"{_container()}/resources/limits/memory", "value": "96Mi"},
            ]),
        ],
    )


def cpu_throttle() -> Fault:
    # nothing in the pod spec changes; the ledger just gets slow
    return Fault(
        name="cpu-throttle",
        summary="the running ledger containers lose almost all their cpu, slow rather than down",
        truth=Truth("ledger", "ledger", "cpu_throttle"),
        steps=[Throttle("ledger", "ledger", millicores=20)],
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
        steps=[PauseSelfHeal("data"), ScaleZero("data", "statefulset/kafka")],
    )


def raft_node_freeze() -> Fault:
    return Fault(
        name="raft-node-freeze",
        summary="one raft-kv node hangs; the cluster keeps quorum and should barely notice",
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


# --- faults tracer was never built for ---
# added after the ranker was finished, with no rules written for them, to
# see how far its reasoning carries to failures it has never seen. graded on
# the component; their kinds are ones tracer doesn't know


def db_stalls() -> Fault:
    # slow, not down. (packet loss was the first try: between pods on one
    # machine linux recovers a lost packet in milliseconds, so nobody felt it)
    return Fault(
        name="db-stalls",
        summary="conveyor's postgres stalls for 700ms of every second: slow, not down",
        truth=Truth("conveyor", "postgres", "slow"),
        steps=[Stall("data", "postgres-0", "postgres", frozen_ms=700, running_ms=300)],
    )


def conn_exhaustion() -> Fault:
    # something opens connection after connection and never lets go, until
    # the apps get "too many clients". one session holds them all through
    # dblink, so ending that session closes every one as a normal disconnect
    hog = ("create extension if not exists dblink; "
           "select count(dblink_connect('tracer_hog_' || i, 'dbname=postgres user=postgres')) "
           "from generate_series(1, (select setting::int from pg_settings where name = 'max_connections')"
           " - (select count(*) from pg_stat_activity) - 6) i; "
           "select pg_sleep(3600) /* tracer-hog */;")
    return Fault(
        name="conn-exhaustion",
        summary="postgres runs out of connections; the apps can't get a new one",
        truth=Truth("conveyor", "postgres", "connections_exhausted"),
        steps=[Exec("data", "postgres-0", "postgres",
                    f'setsid psql -U postgres -c "{hog}" >/dev/null 2>&1 & sleep 8',
                    "psql -U postgres -Atc \"select pg_cancel_backend(pid) from pg_stat_activity "
                    "where query like '%tracer-hog%' and pid <> pg_backend_pid()\" >/dev/null",
                    "hold every spare postgres connection")],
    )


def dns_down() -> Fault:
    # tracer doesn't watch kube-system at all: an honest test of a blind spot
    return Fault(
        name="dns-down",
        summary="the cluster's dns (coredns) goes away; new connections can't resolve names",
        truth=Truth("all", "coredns", "down"),
        steps=[ScaleZero("kube-system", "deployment/coredns")],
    )


UNSEEN = ("db-stalls", "conn-exhaustion", "dns-down")

CATALOG: dict[str, Callable[[], Fault]] = {
    f().name: f
    for f in (bad_release, bad_config, quorum_loss, oom, cpu_throttle,
              db_freeze, network_cut, kafka_down, raft_node_freeze, cloud_down,
              db_stalls, conn_exhaustion, dns_down)
}


def get(name: str) -> Fault:
    try:
        return CATALOG[name]()
    except KeyError:
        raise KeyError(f"no fault called {name!r}; have {', '.join(CATALOG)}") from None
