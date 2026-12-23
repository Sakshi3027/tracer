from tracer import rank
from tracer.detect import Anomaly, Detection
from tracer.topology import Edge, Node, Topology


def topo():
    nodes = {n: Node(n, s, ns, k) for n, s, ns, k in [
        ("ingress/conveyor.orbit.local", "conveyor", "conveyor", "Ingress"),
        ("ingress/activity.orbit.local", "ledger", "ledger", "Ingress"),
        ("ingress/ledger.orbit.local", "ledger", "ledger", "Ingress"),
        ("conveyor-api", "conveyor", "conveyor", "Rollout"),
        ("ledger-activity", "ledger", "ledger", "Deployment"),
        ("ledger", "ledger", "ledger", "Deployment"),
        ("postgres", "data", "data", "StatefulSet"),
        ("ledgerdb", "data", "data", "StatefulSet"),
        ("raft-kv", "raft-kv", "raft-kv", "StatefulSet"),
    ]}
    edges = [Edge("ingress/conveyor.orbit.local", "conveyor-api", "http", "ingress"),
             Edge("ingress/activity.orbit.local", "ledger-activity", "http", "ingress"),
             Edge("ingress/ledger.orbit.local", "ledger", "http", "ingress"),
             Edge("conveyor-api", "postgres", "5432", "env"),
             Edge("ledger-activity", "postgres", "5432", "env"),
             Edge("ledger", "ledgerdb", "5432", "env")]
    return Topology("aws", nodes, edges)


def a(t, component, signal, source="metric", service="x", detail="", score=10.0, user=False):
    return Anomaly(t, "aws", service, component, signal, source, detail, score, user)


def test_the_shared_database_beats_the_apps_that_complain_about_it():
    # the apps' errors are louder and even a little earlier than the
    # database's own warning, but both need postgres and nothing else
    d = Detection("r", 100, [
        a(100, "users/enqueue", "user_error_rate", "user", "conveyor", user=True),
        a(100, "users/feed", "user_error_rate", "user", "activity", user=True),
        a(98, "conveyor-api", "log:error", "log", "conveyor", "pool timed out"),
        a(99, "ledger-activity", "log:error", "log", "ledger", "HikariPool failed"),
        a(105, "postgres-0", "Unhealthy", "k8s", "data", "Readiness probe errored"),
    ])
    cands = rank.rank(d, {"aws": topo()}, {"postgres": 1})
    assert cands[0].name == "postgres" and cands[0].kind == "frozen"
    assert any("depends on postgres" in e for e in cands[1].evidence)


def test_a_suspect_that_explains_none_of_what_users_saw_loses():
    d = Detection("r", 100, [
        a(100, "users/transfer", "user_latency_ms", "user", "ledger", user=True),
        a(90, "conveyor-api", "Killing", "k8s", "conveyor"),
        a(92, "conveyor-api", "oom_events", detail="stopped reporting (last value 0)"),
        a(100, "ledger", "cpu_throttled", detail="appeared at 0.27"),
    ])
    cands = rank.rank(d, {"aws": topo()})
    assert (cands[0].name, cands[0].kind) == ("ledger", "cpu_throttle")


def test_one_raft_node_is_that_node_two_is_quorum():
    one = Detection("r", None, [a(100, "raft-kv-0", "scrape_up", detail="fell from 1 to 0")])
    [c] = rank.rank(one, {"aws": topo()}, {"raft-kv": 3})
    assert (c.name, c.kind) == ("raft-kv-0", "frozen")
    two = Detection("r", None, [a(100, "raft-kv-0", "scrape_up", detail="fell"),
                                a(101, "raft-kv-1", "scrape_up", detail="fell")])
    [c] = rank.rank(two, {"aws": topo()}, {"raft-kv": 3})
    assert (c.name, c.kind) == ("raft-kv", "quorum_loss")


def test_blocked_edges_point_at_the_policy():
    d = Detection("r", None, [
        a(100, "conveyor-api", "edge-blocked", "network", "conveyor", "conveyor-api -> postgres"),
        a(100, "netpol/conveyor", "deleted", "change", "conveyor", "NetworkPolicy gone", 0.0),
    ])
    c = rank.rank(d, {"aws": topo()})[0]
    assert (c.name, c.kind) == ("netpol/conveyor", "network_cut")


def test_one_app_down_at_the_router_is_not_a_cloud_down():
    d = Detection("r", 100, [
        a(100, "users/feed", "user_error_rate", "user", "activity", user=True),
        a(101, "cloud/aws", "cloud-down", "router", "activity", "host=activity.orbit.local"),
        a(95, "ledger-activity", "config-changed", "change", "ledger", "resources memory", 0.0),
        a(99, "ledger-activity", "BackOff", "k8s", "ledger"),
    ])
    names = [c.name for c in rank.rank(d, {"aws": topo()})]
    assert names[0] == "ledger-activity" and "cloud" not in names


def test_the_router_losing_every_host_is_a_cloud_down():
    d = Detection("r", 100, [a(100 + i, "cloud/aws", "cloud-down", "router", s)
                             for i, s in enumerate(["ledger", "conveyor", "activity", "hello"])])
    c = rank.rank(d, {"aws": topo()})[0]
    assert (c.name, c.kind) == ("cloud", "down")


def test_kind_from_a_config_change():
    crash = [a(1, "ledger", "config-changed", "change", detail="env/DB_PASSWORD: - -> 'x'"),
             a(2, "ledger", "BackOff", "k8s")]
    assert rank.infer_kind("ledger", crash, [], 1) == "bad_config"
    quiet = [a(1, "conveyor-api", "config-changed", "change", detail="env/FAULT_RATE: - -> '0.4'")]
    assert rank.infer_kind("conveyor-api", quiet, [], 1) == "bad_release"
    scale = [a(1, "kafka", "config-changed", "change", detail="replicas: 1 -> 0")]
    assert rank.infer_kind("kafka", scale, [], 1) == "down"


def test_a_suspect_in_a_cloud_where_nobody_was_hurt_is_unrelated():
    d = Detection("r", 100, [
        a(100, "ingress/ledger", "p95_seconds", service="ledger", user=True),
        Anomaly(66, "gcp", "data", "ledgerdb-0", "log:error", "log", "read-only transaction", 8.0),
        a(115, "ledger", "cpu_throttled", detail="appeared at 0.37"),
    ])
    t = topo()
    t.nodes["ingress/ledger.orbit.local"].labels = {"ingress": "ledger"}
    gcp = Topology("gcp", t.nodes, t.edges)
    c = rank.rank(d, {"aws": t, "gcp": gcp}, {"ledgerdb": 1})[0]
    assert (c.name, c.cloud, c.kind) == ("ledger", "aws", "cpu_throttle")


def test_a_new_leader_is_a_reaction_not_a_second_broken_node():
    # the frozen node was the leader: the others hold an election
    d = Detection("r", 100, [
        a(100, "users/put", "user_error_rate", "user", "raft-kv", user=True),
        a(99, "raft-kv-0", "Unhealthy", "k8s", "raft-kv", "Liveness probe failed"),
        a(120, "raft-kv-0", "scrape_up", detail="fell from 1 to 0 for 60s, then recovered"),
        a(120, "raft-kv-2", "raft_leader", detail="rose from 0 to 1"),
        a(120, "raft-kv-2", "raft_elections", detail="rose"),
        a(135, "raft-kv-1", "raft_elections", detail="rose"),
    ])
    c = rank.rank(d, {"aws": topo()}, {"raft-kv": 3})[0]
    assert (c.name, c.kind) == ("raft-kv-0", "frozen")
