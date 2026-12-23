import time

from tracer.signals import changes, collect, kube_events, logs, prometheus, router
from tracer.signals.model import Signals, workload_of


def test_workload_of_strips_deployment_hashes_but_keeps_statefulset_ordinals():
    assert workload_of("ledger-6f97d87c97-55jdx") == "ledger"
    assert workload_of("conveyor-api-6f5f447965-dmg8g") == "conveyor-api"
    assert workload_of("raft-kv-0") == "raft-kv-0"
    assert workload_of("postgres-0") == "postgres-0"


def test_k8s_events_keep_warnings_and_rollout_moves_only_in_prod():
    def ev(ns, kind, reason, name="ledger-6f97d87c97-55jdx", obj="Pod"):
        return {"metadata": {"namespace": ns, "creationTimestamp": "2026-12-22T10:00:00Z"},
                "type": kind, "reason": reason, "count": 7, "message": "Back-off restarting",
                "firstTimestamp": "2026-12-22T10:00:01Z",
                "lastTimestamp": "2026-12-22T10:00:05Z",
                "involvedObject": {"kind": obj, "name": name}}
    e = kube_events.from_k8s("aws", ev("ledger", "Warning", "BackOff"))
    assert (e.service, e.component, e.kind, e.count) == ("ledger", "ledger", "BackOff", 7)
    assert e.t == kube_events.ts("2026-12-22T10:00:01Z")  # the first, not the latest, repeat
    assert kube_events.from_k8s("aws", ev("ledger-staging", "Warning", "BackOff")) is None
    assert kube_events.from_k8s("aws", ev("ledger", "Normal", "Pulling")) is None
    rs = kube_events.from_k8s("aws", ev("ledger", "Normal", "SuccessfulCreate",
                                        "ledger-7d8d78899d", "ReplicaSet"))
    assert rs.component == "ledger"


def deployment(env=None, limits=None):
    return {"kind": "Deployment", "metadata": {"name": "ledger"}, "spec": {
        "replicas": 2, "strategy": {"type": "RollingUpdate"},
        "template": {"spec": {"containers": [{
            "name": "ledger", "image": "ghcr.io/x/ledger:1",
            "resources": {"limits": limits or {"memory": "768Mi"}},
            "env": env or [{"name": "A", "value": "1"}]}]}}}}


def test_config_diff_names_the_exact_field():
    before = {"ledger/Deployment/ledger": {"fields": changes.flatten(deployment()), "changed": 1.0}}
    after = {"ledger/Deployment/ledger": {"fields": changes.flatten(deployment(
        env=[{"name": "A", "value": "1"}, {"name": "SPRING_DATASOURCE_PASSWORD", "value": "x"}])),
        "changed": 50.0}}
    [e] = changes.diff("aws", before, after, now=99.0)
    assert e.kind == "config-changed" and e.t == 50.0
    assert "env/SPRING_DATASOURCE_PASSWORD" in e.detail


def test_config_diff_ignores_replica_changes_from_the_hpa():
    d2 = deployment()
    d2["spec"]["replicas"] = 5
    before = {"ledger/Deployment/ledger": {"fields": changes.flatten(deployment()), "changed": 1}}
    after = {"ledger/Deployment/ledger": {"fields": changes.flatten(d2), "changed": 2}}
    assert changes.diff("aws", before, after, 3) == []


def test_a_deleted_network_policy_shows_up():
    np = {"kind": "NetworkPolicy", "metadata": {"name": "allow-own-env-data"}, "spec": {"x": 1}}
    before = {"conveyor/NetworkPolicy/allow-own-env-data": {"fields": changes.flatten(np), "changed": 1}}
    [e] = changes.diff("aws", before, {}, now=10.0)
    assert (e.kind, e.service, e.component) == ("deleted", "conveyor", "netpol/conveyor")


def test_log_templates_fold_repeats_and_keep_the_first_time():
    text = "\n".join([
        "2026-12-22T10:00:01.000Z ERROR connection to 10.43.1.2:5432 refused after 3000ms",
        "2026-12-22T10:00:02.000Z ERROR connection to 10.43.1.9:5432 refused after 3001ms",
        "2026-12-22T10:00:03.000Z INFO all good, job 6f5f447965abcdef done",
        "2026-12-22T09:00:00.000Z ERROR before the window",
    ])
    start = kube_events.ts("2026-12-22T10:00:00Z")
    [e] = logs.parse("aws", "conveyor", "conveyor-worker", text, start, start + 60)
    assert e.count == 2 and e.t == start + 1
    assert e.detail == "ERROR connection to <ip> refused after <n>ms"


def test_log_colours_are_stripped_before_templating():
    line = ("2026-12-22T10:00:01.000Z \x1b[2m2026-12-22T19:42:03.838162Z\x1b[0m "
            "\x1b[33m WARN\x1b[0m \x1b[2mconveyor::worker\x1b[0m: claim failed")
    start = kube_events.ts("2026-12-22T10:00:00Z")
    [e] = logs.parse("aws", "conveyor", "conveyor-worker", line, start, start + 60)
    assert e.detail == "<n> WARN conveyor::worker: claim failed"


def test_router_log_folds_upstream_errors_and_keeps_moves():
    t0 = time.mktime(time.strptime("2026/12/22 10:00:00", "%Y/%m/%d %H:%M:%S"))
    text = "\n".join([
        "2026/12/22 10:00:01 WARN cloud down host=ledger.orbit.local cloud=aws",
        "2026/12/22 10:00:01 WARN traffic moved host=ledger.orbit.local from=aws to=gcp",
        "2026/12/22 10:00:02 WARN upstream error host=ledger.orbit.local cloud=aws err=eof",
        "2026/12/22 10:00:03 WARN upstream error host=ledger.orbit.local cloud=aws err=eof",
    ])
    evs = router.parse(text, t0, t0 + 60)
    assert [e.kind for e in evs] == ["cloud-down", "traffic-moved", "upstream-error"]
    assert evs[0].service == "ledger" and evs[0].cloud == "aws"
    assert evs[2].count == 2


def test_series_labels():
    s = prometheus.label_series("error_ratio", "aws", {"ingress": "ledger-activity"}, [[1, "0.5"]])
    assert (s.service, s.component, s.points) == ("ledger", "ingress/ledger-activity", [(1.0, 0.5)])
    s = prometheus.label_series("p95_seconds", "aws",
                                {"ingress": "ledger", "host": "activity.orbit.local"}, [[1, "2"]])
    assert (s.name, s.service, s.component) == ("p95_seconds", "ledger", "ingress/activity.orbit.local")
    s = prometheus.label_series("memory_bytes", "gcp",
                                {"namespace": "data", "pod": "postgres-0", "container": "postgres"},
                                [[1, "10"]])
    assert (s.service, s.component) == ("data", "postgres-0")
    assert prometheus.label_series("x", "aws", {"namespace": "kube-system"}, [[1, "1"]]) is None


class Unreachable:
    def kubectl(self, cloud, *a, **k):
        raise RuntimeError("connection refused")


def test_an_unreachable_cloud_is_itself_a_signal(tmp_path):
    sig = collect.collect(Unreachable(), "r1", 0, 100)
    assert {(e.cloud, e.kind) for e in sig.events} == {("aws", "cloud-unreachable"),
                                                        ("gcp", "cloud-unreachable")}
    collect.save(sig, tmp_path / "s.json")
    assert collect.load(tmp_path / "s.json") == sig
    assert isinstance(Signals.from_dict(sig.to_dict()), Signals)


def test_change_time_ignores_status_and_controller_writes():
    obj = {"metadata": {"managedFields": [
        {"manager": "kubectl-patch", "operation": "Update", "time": "2026-12-22T10:00:00Z"},
        {"manager": "k3s", "operation": "Update", "subresource": "status", "time": "2026-12-22T10:05:00Z"},
        {"manager": "rollouts-controller", "operation": "Update", "time": "2026-12-22T10:06:00Z"},
    ]}}
    assert changes.last_changed(obj) == kube_events.ts("2026-12-22T10:00:00Z")


def test_a_scale_is_a_change():
    obj = {"metadata": {"managedFields": [
        {"manager": "argocd-controller", "operation": "Apply", "time": "2026-12-22T08:00:00Z"},
        {"manager": "kubectl", "operation": "Update", "subresource": "scale", "time": "2026-12-22T10:00:00Z"},
    ]}}
    assert changes.last_changed(obj) == kube_events.ts("2026-12-22T10:00:00Z")


class EventCluster:
    def __init__(self, items):
        self.items = items

    def get_json(self, cloud, *args):
        return {"items": self.items}


def k8s_event(uid, count, first, last, reason="Unhealthy", name="postgres-0"):
    return {"metadata": {"namespace": "data", "uid": uid}, "type": "Warning", "reason": reason,
            "count": count, "message": "probe failed",
            "firstTimestamp": first, "lastTimestamp": last,
            "involvedObject": {"kind": "Pod", "name": name}}


def test_an_event_reused_from_an_earlier_incident_starts_at_its_new_run():
    T = kube_events.ts
    old = k8s_event("u1", 10, "2026-12-22T08:00:00Z", "2026-12-22T08:05:00Z")
    base = kube_events.snapshot(EventCluster([old]), "aws", T("2026-12-22T10:00:00Z"))
    now = k8s_event("u1", 13, "2026-12-22T08:00:00Z", "2026-12-22T10:01:00Z")
    [e] = kube_events.collect(EventCluster([now]), "aws", T("2026-12-22T09:58:00Z"),
                              T("2026-12-22T10:02:00Z"), base)
    assert e.count == 3 and T("2026-12-22T10:00:00Z") <= e.t < T("2026-12-22T10:01:00Z")


def test_a_warning_already_firing_at_the_snapshot_is_dropped():
    T = kube_events.ts
    hpa = k8s_event("u2", 500, "2026-12-22T06:00:00Z", "2026-12-22T09:59:30Z", "FailedGetResourceMetric", "hello")
    base = kube_events.snapshot(EventCluster([hpa]), "aws", T("2026-12-22T10:00:00Z"))
    later = k8s_event("u2", 502, "2026-12-22T06:00:00Z", "2026-12-22T10:01:00Z", "FailedGetResourceMetric", "hello")
    assert kube_events.collect(EventCluster([later]), "aws", T("2026-12-22T09:58:00Z"),
                               T("2026-12-22T10:02:00Z"), base) == []


def test_a_change_is_never_older_than_the_snapshot_it_was_found_against():
    before = {"data/StatefulSet/kafka": {"fields": {"replicas": "1"}, "changed": 100.0}}
    after = {"data/StatefulSet/kafka": {"fields": {"replicas": "0"}, "changed": 100.0}}
    [e] = changes.diff("aws", before, after, now=900.0, since=500.0)
    assert e.t == 500.0 and "replicas: 1 -> 0" in e.detail


def test_front_door_names_are_repaired_on_load():
    from tracer.signals.model import Series
    bad = [Series("conveyor.orbit.local", "aws", "conveyor", "ingress/conveyor.orbit.local", [(1, v)])
           for v in (2.5, 0.01, 0.3)]
    sig = collect.repair_names(Signals("r", 0, 1, [], bad))
    assert [s.name for s in sig.series] == ["requests", "error_ratio", "p95_seconds"]
