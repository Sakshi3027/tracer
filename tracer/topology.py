"""The service map: what calls what, and whether the network lets it.

Built from what the cluster already says about itself, so it can't drift
from reality the way a hand drawn diagram does:

  - ingresses: which host goes to which workload
  - app config: every connection string, bootstrap list and peer list in a
    workload's env and args that names a service in the cluster
  - network policies: for each of those edges, whether traffic is allowed
    right now, worked out with the same rules kubernetes uses

An edge the app is configured to use but the network blocks is exactly what
a bad policy change looks like, and nothing in the pods would say so.
"""

from __future__ import annotations

import base64
import json
import re
from collections import deque
from dataclasses import asdict, dataclass, field

from tracer.signals.model import NAMESPACES

WORKLOADS = ("deployments", "statefulsets", "rollouts.argoproj.io")


@dataclass
class Node:
    name: str
    service: str
    namespace: str
    kind: str  # Deployment, StatefulSet, Rollout, Ingress
    labels: dict = field(default_factory=dict)


@dataclass
class Edge:
    src: str
    dst: str
    port: str
    via: str  # where the edge was found: ingress, env DB_URL, args, ...
    allowed: bool = True


@dataclass
class Topology:
    cloud: str
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)

    def depends_on(self, name: str) -> list[str]:
        return sorted({e.dst for e in self.edges if e.src == name and e.dst != name})

    def dependents(self, name: str) -> list[str]:
        return sorted({e.src for e in self.edges if e.dst == name and e.src != name})

    def blast_radius(self, name: str) -> list[str]:
        """Everything that, directly or not, needs this node to work."""
        seen, todo = set(), deque([name])
        while todo:
            for up in self.dependents(todo.popleft()):
                if up not in seen:
                    seen.add(up)
                    todo.append(up)
        return sorted(seen)

    def blocked(self) -> list[Edge]:
        return [e for e in self.edges if not e.allowed]

    def to_dict(self) -> dict:
        return {"cloud": self.cloud, "nodes": {k: asdict(v) for k, v in self.nodes.items()},
                "edges": [asdict(e) for e in self.edges]}

    @classmethod
    def from_dict(cls, d: dict) -> Topology:
        return cls(d["cloud"], {k: Node(**v) for k, v in d["nodes"].items()},
                   [Edge(**e) for e in d["edges"]])

    def mermaid(self) -> str:
        lines = ["flowchart LR"]
        ids = {name: f"n{i}" for i, name in enumerate(sorted(self.nodes))}
        for name, i in ids.items():
            lines.append(f'  {i}["{name}"]')
        for e in self.edges:
            if e.src == e.dst:
                continue
            arrow = "-->" if e.allowed else "-.->|blocked|"
            lines.append(f"  {ids[e.src]} {arrow} {ids[e.dst]}")
        return "\n".join(lines)


# --- label selectors and network policy, as kubernetes evaluates them ---

def selects(selector: dict | None, labels: dict) -> bool:
    if selector is None:
        return False
    for k, v in (selector.get("matchLabels") or {}).items():
        if labels.get(k) != v:
            return False
    for expr in selector.get("matchExpressions") or []:
        k, op, vals = expr["key"], expr["operator"], expr.get("values") or []
        if op == "In" and labels.get(k) not in vals:
            return False
        if op == "NotIn" and labels.get(k) in vals:
            return False
        if op == "Exists" and k not in labels:
            return False
        if op == "DoesNotExist" and k in labels:
            return False
    return True


def _peer_matches(peer: dict, policy_ns: str, ns: str, ns_labels: dict, pod_labels: dict) -> bool:
    if "ipBlock" in peer:
        return False  # pod to pod traffic inside the cluster never matches an ipBlock here
    if "namespaceSelector" in peer:
        if not selects(peer["namespaceSelector"], ns_labels):
            return False
        return "podSelector" not in peer or selects(peer["podSelector"], pod_labels)
    return ns == policy_ns and selects(peer.get("podSelector", {}), pod_labels)


def _port_matches(rule: dict, port: str) -> bool:
    ports = rule.get("ports")
    return not ports or any(str(p.get("port")) == str(port) for p in ports)


def _direction_allows(policies: list[dict], direction: str, own_ns: str, own_labels: dict,
                      peer_ns: str, peer_ns_labels: dict, peer_labels: dict, port: str) -> bool:
    key, peers_key = ("egress", "to") if direction == "Egress" else ("ingress", "from")
    applying = [p for p in policies
                if p["metadata"]["namespace"] == own_ns
                and direction in (p["spec"].get("policyTypes") or ["Ingress"])
                and selects(p["spec"].get("podSelector", {}), own_labels)]
    if not applying:
        return True  # no policy selects the pod in this direction: open
    for p in applying:
        for rule in p["spec"].get(key) or []:
            peers = rule.get(peers_key)
            peer_ok = not peers or any(
                _peer_matches(peer, own_ns, peer_ns, peer_ns_labels, peer_labels) for peer in peers)
            if peer_ok and _port_matches(rule, port):
                return True
    return False


def allowed(policies, ns_labels: dict[str, dict], src: Node, dst: Node, port: str) -> bool:
    return (_direction_allows(policies, "Egress", src.namespace, src.labels,
                              dst.namespace, ns_labels.get(dst.namespace, {}), dst.labels, port)
            and _direction_allows(policies, "Ingress", dst.namespace, dst.labels,
                                  src.namespace, ns_labels.get(src.namespace, {}), src.labels, port))


# --- finding edges in config ---

# a service name as a host: after //, @, =, a comma, a quote or a space, and
# followed by .namespace, .$VAR or :port
HOST = re.compile(r"(?:^|(?<=[/@=,\s\"']))([a-z0-9]([-a-z0-9]*[a-z0-9])?)(\.[$a-zA-Z0-9{}_-]+)*(?::(\d+))?")


def host_refs(text: str, services: dict[tuple[str, str], dict], own_ns: str):
    """Yield (namespace, service, port) for every service a string points at.

    postgres.data:5432, kafka.data.svc.cluster.local:9092 and
    raft-kv-peers.$NAMESPACE.svc all count. A bare word doesn't: it needs a
    domain or a port to look like a host."""
    for m in HOST.finditer(text):
        name, port = m.group(1), m.group(4)
        parts = [p for p in m.group(0)[len(name):].split(":")[0].split(".") if p]
        if not parts and not port:
            continue
        ns = own_ns
        if parts and not parts[0].startswith("$") and "{" not in parts[0]:
            ns = parts[0]
        if (ns, name) in services:
            yield ns, name, port


def container_strings(kube, cloud: str, ns: str, pod_spec: dict):
    """Every env value and arg, with secret and config map values looked up,
    paired with where it came from."""
    for c in pod_spec.get("containers", []):
        for e in c.get("env", []):
            if "value" in e:
                yield f"env {e['name']}", e["value"]
                continue
            ref = (e.get("valueFrom") or {})
            for kind, key in (("secretKeyRef", "secret"), ("configMapKeyRef", "configmap")):
                if kind in ref:
                    try:
                        data = kube.get_json(cloud, "-n", ns, key, ref[kind]["name"]).get("data", {})
                        raw = data.get(ref[kind]["key"], "")
                        yield f"env {e['name']}", (base64.b64decode(raw).decode(errors="replace")
                                                   if kind == "secretKeyRef" else raw)
                    except Exception:  # noqa: BLE001  (an optional secret that isn't there)
                        pass
        for part in (c.get("command") or []) + (c.get("args") or []):
            yield "args", part


def build(kube, cloud: str) -> Topology:
    topo = Topology(cloud)
    ns_labels = {n["metadata"]["name"]: n["metadata"].get("labels", {})
                 for n in kube.get_json(cloud, "namespaces")["items"]}
    services: dict[tuple[str, str], dict] = {}
    specs: dict[str, tuple[str, dict]] = {}
    policies: list[dict] = []
    ingresses = []
    for ns, service in NAMESPACES.items():
        if ns not in ns_labels:
            continue
        for kind in WORKLOADS:
            try:
                items = kube.get_json(cloud, "-n", ns, kind)["items"]
            except Exception:  # noqa: BLE001  (no rollouts crd)
                continue
            for w in items:
                name = w["metadata"]["name"]
                tmpl = w["spec"]["template"]
                topo.nodes[name] = Node(name, service, ns, w["kind"],
                                        tmpl.get("metadata", {}).get("labels", {}))
                specs[name] = (ns, tmpl["spec"])
        for s in kube.get_json(cloud, "-n", ns, "services")["items"]:
            services[(ns, s["metadata"]["name"])] = s
        policies += kube.get_json(cloud, "-n", ns, "networkpolicies")["items"]
        ingresses += kube.get_json(cloud, "-n", ns, "ingresses")["items"]

    def workload_for(ns: str, svc: str) -> str | None:
        sel = dict(services[(ns, svc)]["spec"].get("selector") or {})
        # argo rollouts adds its own hash to the selector at runtime; the
        # template doesn't carry it
        sel.pop("rollouts-pod-template-hash", None)
        for node in topo.nodes.values():
            if node.namespace == ns and node.kind != "Ingress" and sel \
                    and all(node.labels.get(k) == v for k, v in sel.items()):
                return node.name
        return None

    def first_port(ns: str, svc: str) -> str:
        ports = services[(ns, svc)]["spec"].get("ports") or [{}]
        return str(ports[0].get("targetPort") or ports[0].get("port", ""))

    # one entry point per host: users reach ledger.orbit.local and
    # activity.orbit.local separately even when one ingress object serves both
    for ing in ingresses:
        ns = ing["metadata"]["namespace"]
        for rule in ing["spec"].get("rules", []):
            node = f"ingress/{rule.get('host') or ing['metadata']['name']}"
            topo.nodes.setdefault(node, Node(node, NAMESPACES[ns], ns, "Ingress",
                                             {"ingress": ing["metadata"]["name"]}))
            for path in rule.get("http", {}).get("paths", []):
                svc = path["backend"]["service"]["name"]
                dst = workload_for(ns, svc) if (ns, svc) in services else None
                if dst and not any(e.src == node and e.dst == dst for e in topo.edges):
                    topo.edges.append(Edge(node, dst, first_port(ns, svc), "ingress"))

    seen = set()
    for name, (ns, spec) in specs.items():
        for via, text in container_strings(kube, cloud, ns, spec):
            for dns, svc, port in host_refs(text, services, ns):
                dst = workload_for(dns, svc)
                if dst is None or (name, dst) in seen:
                    continue
                seen.add((name, dst))
                topo.edges.append(Edge(name, dst, port or first_port(dns, svc), via))

    # ingress traffic comes from the controller's namespace
    controller = Node("ingress-nginx", "platform", "ingress-nginx", "Ingress",
                      {"app.kubernetes.io/name": "ingress-nginx"})
    for e in topo.edges:
        src = controller if topo.nodes[e.src].kind == "Ingress" else topo.nodes[e.src]
        dst = topo.nodes[e.dst]
        e.allowed = src.name == dst.name or allowed(policies, ns_labels, src, dst, e.port)
    return topo


def save(topo: Topology, path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(topo.to_dict()))
