import base64

from tracer import topology
from tracer.topology import Node, allowed, host_refs, selects

SERVICES = {("data", "postgres"): {}, ("data", "kafka"): {}, ("raft-kv", "raft-kv-peers"): {},
            ("ledger", "ledger"): {}}


def refs(text, ns="conveyor"):
    return list(host_refs(text, SERVICES, ns))


def test_hosts_in_connection_strings():
    assert refs("postgres://conveyor:pw@postgres.data:5432/conveyor") == [("data", "postgres", "5432")]
    assert refs("jdbc:postgresql://postgres.data:5432/activity") == [("data", "postgres", "5432")]
    assert refs("kafka.data.svc.cluster.local:9092") == [("data", "kafka", "9092")]
    assert refs('domain="raft-kv-peers.$NAMESPACE.svc.cluster.local"', "raft-kv") == \
        [("raft-kv", "raft-kv-peers", None)]


def test_bare_words_and_unknown_hosts_are_not_edges():
    assert refs("ledger") == []  # a word, not a host
    assert refs("pessimistic") == []
    assert refs("https://example.com:443") == []


def test_selectors():
    assert selects({}, {"a": "1"})
    assert selects({"matchLabels": {"a": "1"}}, {"a": "1", "b": "2"})
    assert not selects({"matchLabels": {"a": "2"}}, {"a": "1"})
    assert selects({"matchExpressions": [{"key": "a", "operator": "In", "values": ["1", "3"]}]},
                   {"a": "1"})
    assert not selects({"matchExpressions": [{"key": "a", "operator": "Exists"}]}, {})
    assert not selects(None, {})


def np(ns, types, egress=None, ingress=None, pods=None):
    spec = {"podSelector": pods or {}, "policyTypes": types}
    if egress is not None:
        spec["egress"] = egress
    if ingress is not None:
        spec["ingress"] = ingress
    return {"metadata": {"namespace": ns}, "spec": spec}


NS = {"conveyor": {"orbitops/tier": "app", "orbitops/env": "prod"},
      "data": {"orbitops/tier": "platform", "orbitops/env": "prod"},
      "ingress-nginx": {"kubernetes.io/metadata.name": "ingress-nginx"}}
APP = Node("conveyor-api", "conveyor", "conveyor", "Rollout", {"app": "conveyor"})
DB = Node("postgres", "data", "data", "StatefulSet", {"app": "postgres"})

# the orbitops policies: default deny both ways, apps may reach their own
# env's data on 5432, data takes 5432 from its own env's apps
DENY = [np("conveyor", ["Ingress", "Egress"]), np("data", ["Ingress", "Egress"])]
APP_TO_DATA = np("conveyor", ["Egress"], egress=[{
    "to": [{"namespaceSelector": {"matchLabels": {"orbitops/tier": "platform", "orbitops/env": "prod"}}}],
    "ports": [{"port": 5432, "protocol": "TCP"}]}])
DATA_IN = np("data", ["Ingress"], ingress=[{
    "from": [{"namespaceSelector": {"matchLabels": {"orbitops/tier": "app", "orbitops/env": "prod"}}}],
    "ports": [{"port": "5432"}]}])

APP_IN = np("conveyor", ["Ingress"], ingress=[{
    "from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "ingress-nginx"}}}]}])


def test_no_policies_means_open():
    assert allowed([], NS, APP, DB, "5432")


def test_orbitops_policies_allow_the_database_and_nothing_else():
    pols = DENY + [APP_TO_DATA, DATA_IN]
    assert allowed(pols, NS, APP, DB, "5432")
    assert not allowed(pols, NS, APP, DB, "9092")


def test_removing_either_side_blocks_it():
    assert not allowed(DENY + [DATA_IN], NS, APP, DB, "5432")  # egress gone: the network-cut fault
    assert not allowed(DENY + [APP_TO_DATA], NS, APP, DB, "5432")


def test_staging_apps_cant_reach_prod_data():
    staging = Node("conveyor-api", "conveyor", "conveyor-staging", "Rollout", {"app": "conveyor"})
    ns = NS | {"conveyor-staging": {"orbitops/tier": "app", "orbitops/env": "staging"}}
    pols = DENY + [DATA_IN, np("conveyor-staging", ["Egress"], egress=[{"to": []}])]
    assert not allowed(pols, ns, staging, DB, "5432")


class FakeCluster:
    """Just enough of a cluster for build()."""

    def __init__(self, policies):
        secret = base64.b64encode(b"postgres://u:p@postgres.data:5432/conveyor").decode()
        self.objects = {
            "namespaces": [{"metadata": {"name": n, "labels": labels}} for n, labels in NS.items()],
            ("conveyor", "deployments"): [{"kind": "Deployment", "metadata": {"name": "conveyor-api"},
                "spec": {"template": {"metadata": {"labels": {"app": "conveyor"}}, "spec": {"containers": [
                    {"name": "c", "env": [{"name": "DATABASE_URL", "valueFrom": {"secretKeyRef": {
                        "name": "db", "key": "url"}}}]}]}}}}],
            ("data", "statefulsets"): [{"kind": "StatefulSet", "metadata": {"name": "postgres"},
                "spec": {"template": {"metadata": {"labels": {"app": "postgres"}}, "spec": {"containers": []}}}}],
            ("data", "services"): [{"metadata": {"name": "postgres"}, "spec": {
                "selector": {"app": "postgres"}, "ports": [{"port": 5432}]}}],
            ("conveyor", "services"): [{"metadata": {"name": "conveyor"}, "spec": {
                "selector": {"app": "conveyor", "rollouts-pod-template-hash": "abc"},
                "ports": [{"port": 80, "targetPort": "http"}]}}],
            ("conveyor", "ingresses"): [{"metadata": {"name": "conveyor", "namespace": "conveyor"}, "spec": {
                "rules": [{"host": "conveyor.orbit.local", "http": {"paths": [
                    {"backend": {"service": {"name": "conveyor"}}}, {"backend": {"service": {"name": "conveyor"}}}]}}]}}],
            ("conveyor", "secret", "db"): {"data": {"url": secret}},
        }
        self.policies = policies

    def get_json(self, cloud, *args):
        if args == ("namespaces",):
            return {"items": self.objects["namespaces"]}
        if args[-1] == "networkpolicies":
            return {"items": [p for p in self.policies if p["metadata"]["namespace"] == args[1]]}
        if len(args) == 4:
            return self.objects[(args[1], args[2], args[3])]
        return {"items": self.objects.get((args[1], args[2]), [])}


def test_build_finds_the_edges_and_the_blocked_one():
    topo = topology.build(FakeCluster(DENY + [APP_IN, APP_TO_DATA, DATA_IN]), "aws")
    edges = {(e.src, e.dst): e for e in topo.edges}
    assert set(edges) == {("ingress/conveyor.orbit.local", "conveyor-api"), ("conveyor-api", "postgres")}
    assert edges[("conveyor-api", "postgres")].via == "env DATABASE_URL"
    assert topo.blocked() == []
    assert topo.blast_radius("postgres") == ["conveyor-api", "ingress/conveyor.orbit.local"]

    cut = topology.build(FakeCluster(DENY + [APP_IN, DATA_IN]), "aws")
    assert [(e.src, e.dst) for e in cut.blocked()] == [("conveyor-api", "postgres")]
    assert "-.->|blocked|" in cut.mermaid()
    assert topology.Topology.from_dict(cut.to_dict()) == cut
