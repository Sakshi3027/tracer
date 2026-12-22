"""What changed: the first question on any call.

Three sources:
  - new ReplicaSets and ControllerRevisions, which is every rollout of a
    deployment, statefulset or argo rollout, whoever started it
  - argo cd's sync history, which is every change that came through git
  - a diff of the config tracer saw before against the config now, which
    catches what the other two miss: a deleted network policy, a hand edited
    env var, a limit someone changed with kubectl

The snapshot plays the part an audit log plays in a real cluster. These
local clusters don't keep one, so tracer keeps its own.
"""

from __future__ import annotations

import time

from tracer.signals.kube_events import ts
from tracer.signals.model import NAMESPACES, Event

WORKLOADS = ("deployments", "statefulsets", "rollouts.argoproj.io")


def flatten(obj: dict) -> dict[str, str]:
    """The parts of a workload or network policy that change behaviour."""
    spec = obj.get("spec", {})
    kind = obj.get("kind", "")
    out: dict[str, str] = {}
    if kind == "NetworkPolicy":
        out["spec"] = repr(spec)
        return out
    out["replicas"] = str(spec.get("replicas"))
    out["strategy"] = repr(spec.get("strategy", spec.get("updateStrategy")))
    for c in spec.get("template", {}).get("spec", {}).get("containers", []):
        p = f"container/{c['name']}"
        out[f"{p}/image"] = c.get("image", "")
        out[f"{p}/resources"] = repr(c.get("resources", {}))
        for e in c.get("env", []):
            out[f"{p}/env/{e['name']}"] = repr(e.get("value", e.get("valueFrom")))
    return out


# controllers that rewrite an object as part of their normal job; their
# writes follow a change, they aren't one
CONTROLLERS = {"rollouts-controller", "k3s", "kube-controller-manager", "kubelet"}


def last_changed(obj: dict) -> float | None:
    """When someone (kubectl, argo cd, terraform, a person) last wrote the
    object. Status writes happen all the time and controller writes follow a
    change, so neither counts. A scale is a change, even though it goes
    through its own subresource."""
    fields = obj.get("metadata", {}).get("managedFields", [])
    times = [ts(m.get("time")) for m in fields
             if m.get("subresource") != "status" and m.get("manager") not in CONTROLLERS]
    times = [t for t in times if t]
    return max(times) if times else None


def snapshot(kube, cloud: str) -> dict:
    """{"t": when, "objects": {ns/kind/name: {"fields", "changed"}}}"""
    snap: dict[str, dict] = {}
    for ns in NAMESPACES:
        for kind in (*WORKLOADS, "networkpolicies"):
            try:
                items = kube.get_json(cloud, "-n", ns, kind, "--show-managed-fields")["items"]
            except Exception:  # noqa: BLE001  (no rollouts crd on a cluster is fine)
                continue
            for obj in items:
                key = f"{ns}/{obj['kind']}/{obj['metadata']['name']}"
                snap[key] = {"fields": flatten(obj), "changed": last_changed(obj)}
    return {"t": time.time(), "objects": snap}


def diff(cloud: str, before: dict, after: dict, now: float, since: float | None = None
         ) -> list[Event]:
    """Changes between two snapshots' objects. Whatever changed did so after
    the first snapshot was taken (since), so no change time is earlier than
    that, even when the object's own record of it got lost along the way."""
    out = []

    def when(t: float | None) -> float:
        t = t or now
        return max(t, since) if since else t

    for key in sorted(set(before) | set(after)):
        ns, kind, name = key.split("/", 2)
        service = NAMESPACES[ns]
        component = f"netpol/{ns}" if kind == "NetworkPolicy" else name
        if key not in after:
            out.append(Event(now, cloud, "change", service, component, "deleted",
                             f"{kind} {name} is gone (seen at collection, deleted some time before)"))
            continue
        if key not in before:
            out.append(Event(when(after[key]["changed"]), cloud, "change", service, component,
                             "created", f"{kind} {name}"))
            continue
        a, b = before[key]["fields"], after[key]["fields"]
        changed = [f for f in sorted(set(a) | set(b)) if a.get(f) != b.get(f)]
        changed = [f for f in changed if f != "replicas" or kind != "Deployment"]  # the hpa's job
        if changed:
            t = when(after[key]["changed"])
            detail = "; ".join(f"{f}: {a.get(f, '-')} -> {b.get(f, '-')}" for f in changed)
            out.append(Event(t, cloud, "change", service, component, "config-changed",
                             f"{kind} {name}: {detail}"[:500]))
    return out


def revisions(kube, cloud: str, start: float, end: float) -> list[Event]:
    """Every rollout leaves a new ReplicaSet or ControllerRevision behind."""
    out = []
    for ns, service in NAMESPACES.items():
        for kind in ("replicasets", "controllerrevisions"):
            for obj in kube.get_json(cloud, "-n", ns, kind)["items"]:
                t = ts(obj["metadata"].get("creationTimestamp"))
                if t is None or not start <= t <= end:
                    continue
                owner = (obj["metadata"].get("ownerReferences") or [{}])[0]
                images = ""
                if kind == "replicasets":
                    cs = obj["spec"]["template"]["spec"].get("containers", [])
                    images = ", ".join(c.get("image", "") for c in cs)
                out.append(Event(t, cloud, "change", service, owner.get("name", "?"),
                                 "new-revision",
                                 f"{owner.get('kind', '?')} {owner.get('name', '?')} "
                                 f"rolled to {obj['metadata']['name']} {images}".strip()))
    return out


def argo_syncs(kube, cloud: str, start: float, end: float) -> list[Event]:
    out = []
    for app in kube.get_json(cloud, "-n", "argocd", "applications")["items"]:
        ns = app["spec"].get("destination", {}).get("namespace", "")
        service = NAMESPACES.get(ns)
        if service is None:
            continue
        for h in app.get("status", {}).get("history", []) or []:
            t = ts(h.get("deployedAt"))
            if t and start <= t <= end:
                rev = h.get("revision") or (h.get("revisions") or ["?"])[0]
                out.append(Event(t, cloud, "change", service, app["metadata"]["name"],
                                 "argo-sync", f"synced git revision {str(rev)[:12]}"))
    return out


def collect(kube, cloud: str, start: float, end: float,
            baseline: dict | None = None) -> list[Event]:
    events = revisions(kube, cloud, start, end) + argo_syncs(kube, cloud, start, end)
    if baseline is not None:
        now = snapshot(kube, cloud)
        events += diff(cloud, baseline["objects"], now["objects"], now["t"], baseline["t"])
    return sorted(events, key=lambda e: e.t)
