"""Ranking: out of everything that looked wrong, what most likely broke first.

Detection finds dozens of anomalies in a real incident, and most of them are
victims: every service that talks to a frozen database logs errors about it.
Ranking turns those anomalies into a short list of suspects, each one with
the evidence for it, scored on what an engineer would look at:

  - timing: the cause goes wrong before, or as, users notice. Victims follow
  - the service map: the cause sits upstream of everything users saw fail,
    and what it would take down matches what actually went down
  - victims: a suspect that depends on another suspect which went wrong
    earlier is probably just feeling it
  - direct evidence: a change, a blocked path, a dead cloud, an oom kill,
    cpu throttling, a process that stopped answering. These say what
    happened, not just that something did

Every number here is something a person can read in the evidence list.
Nothing is learned from the runs it gets graded on.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field

from tracer.detect import Anomaly, Detection
from tracer.topology import Topology

# which entry point each synthetic user goes through
ENTRY = {"conveyor": "ingress/conveyor.orbit.local", "activity": "ingress/activity.orbit.local",
         "ledger": "ingress/ledger.orbit.local", "hello": "ingress/hello.orbit.local",
         "raft-kv": "raft-kv"}

# evidence that says what happened, and how much it counts
DIRECT = {"config-changed": 1.0, "deleted": 1.0, "edge-blocked": 1.0, "cloud-unreachable": 1.5,
          "cloud-down": 1.2, "oom_events": 1.0, "cpu_throttled": 1.0, "scrape_up": 0.6,
          "new-revision": 0.4, "argo-sync": 0.4, "Killing": 0.2, "BackOff": 0.5,
          "Unhealthy": 0.4}


@dataclass
class Candidate:
    name: str  # what tracer thinks broke: postgres, conveyor-api, netpol/conveyor, cloud
    cloud: str
    kind: str  # what it thinks happened to it
    score: float
    onset: float
    instances: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    anomalies: list[Anomaly] = field(default_factory=list, repr=False)


def suspect_of(a: Anomaly, workloads: set[str]) -> str | None:
    """Which suspect an anomaly counts towards, or None for a pure symptom."""
    if a.source == "user" or a.component.startswith(("ingress/", "users/")):
        return None
    if a.signal == "cloud-unreachable":
        return "cloud"
    if a.source == "router":
        return None  # the router saw one app go down: a symptom (a whole cloud is handled below)
    if a.signal == "edge-blocked":
        return f"netpol/{a.service}"  # the policy that blocks it, not the app it blocks
    return a.component


def workload_of_instance(name: str, workloads: set[str]) -> str:
    """raft-kv-1 -> raft-kv when raft-kv is a statefulset; anything else stays."""
    m = re.fullmatch(r"(.+)-(\d+)", name)
    return m.group(1) if m and m.group(1) in workloads else name


def group(detection: Detection, workloads: set[str], replicas: dict[str, int]
          ) -> dict[tuple[str, str], list[Anomaly]]:
    by: dict[tuple[str, str], list[Anomaly]] = defaultdict(list)
    for a in detection.anomalies:
        s = suspect_of(a, workloads)
        if s is None:
            continue
        by[(workload_of_instance(s, workloads), a.cloud)].append(a)
    # the router losing most hosts of one cloud at once is that cloud going down
    downs: dict[str, list[Anomaly]] = defaultdict(list)
    for a in detection.anomalies:
        if a.source == "router" and a.signal == "cloud-down":
            downs[a.cloud].append(a)
    for cloud, anoms in downs.items():
        if len({a.service for a in anoms}) >= 3 and \
                max(a.t for a in anoms) - min(a.t for a in anoms) <= 30:
            by[("cloud", cloud)].extend(anoms)
    # a statefulset where only one of several pods is in trouble: that pod is
    # the suspect (one raft node hung is a different story to two). a pod is
    # in trouble when its own health says so; the others taking over (a new
    # leader, an election) is them reacting, not breaking
    out = {}
    for (name, cloud), anoms in by.items():
        pods = sorted(troubled(anoms, name, workloads))
        if len(pods) == 1 and replicas.get(name, 1) > 1:
            name = pods[0]
        out[(name, cloud)] = anoms
    return out


HEALTH = {"scrape_up", "Unhealthy", "Killing", "BackOff", "oom_events", "OOMKilling",
          "cpu_throttled"}


def troubled(anoms: list[Anomaly], workload: str, workloads: set[str]) -> set[str]:
    """Pods of a statefulset whose own health went wrong."""
    return {a.component for a in anoms if a.component != workload
            and workload_of_instance(a.component, workloads) == workload
            and a.signal in HEALTH}


def infer_kind(name: str, anoms: list[Anomaly], instances: list[str], replicas: int) -> str:
    sig = {a.signal for a in anoms}
    text = " ".join(a.detail for a in anoms)
    if name == "cloud":
        return "down"
    if name.startswith("netpol/") or "edge-blocked" in sig:
        return "network_cut"
    if re.search(r"replicas: [1-9]\d* -> 0", text):
        return "down"
    rose = {a.signal for a in anoms if "stopped reporting" not in a.detail}
    if "oom_events" in rose or "OOMKilled" in text or ("resources" in text and "memory" in text
                                                       and sig & {"BackOff", "Killing"}):
        return "oom"
    if "cpu_throttled" in rose:
        return "cpu_throttle"
    changed = [a for a in anoms if a.signal == "config-changed"]
    if changed:
        crash = sig & {"BackOff", "Unhealthy"} or "probe failed" in text
        return "bad_config" if crash else "bad_release"
    went_quiet = any(a.signal == "scrape_up" for a in anoms) or "probe errored" in text \
        or "context deadline" in text
    if went_quiet:
        if replicas >= 3 and len(instances) >= (replicas // 2 + 1):
            return "quorum_loss"
        return "frozen"
    return "unknown"


def footprint(name: str, cloud: str, topo: Topology | None) -> set[str]:
    """Entry points that would break if this suspect broke."""
    if topo is None:
        return set()
    entries = {n for n in topo.nodes if n.startswith("ingress/")} | {"raft-kv"}
    if name == "cloud":
        return entries
    if name.startswith("netpol/"):
        ns = name.split("/", 1)[1]
        starts = [n for n, node in topo.nodes.items() if node.namespace == ns
                  and not n.startswith("ingress/")]
    else:
        base = workload_of_instance(name, set(topo.nodes))
        starts = [base] if base in topo.nodes else []
    hit = set()
    for s in starts:
        hit |= ({s} | set(topo.blast_radius(s))) & entries
    return hit


def rank(detection: Detection, topologies: dict[str, Topology | None],
         replicas: dict[str, int] | None = None) -> list[Candidate]:
    replicas = replicas or {}
    workloads = set()
    for topo in topologies.values():
        if topo:
            workloads |= set(topo.nodes)
    groups = group(detection, workloads, replicas)

    # what users saw fail, as entry points
    hurt_by_cloud: dict[str, set[str]] = defaultdict(set)
    for a in detection.symptoms():
        if a.source == "user":
            hurt_by_cloud[a.cloud].add(ENTRY.get(a.service, a.service))
        elif a.component.startswith("ingress/"):
            topo = topologies.get(a.cloud)
            if topo is None or a.component in topo.nodes:
                hurt_by_cloud[a.cloud].add(a.component)
            else:
                # named by ingress object (runs from before metrics were by
                # host): every host that ingress serves
                name = a.component.split("/", 1)[1]
                hurt_by_cloud[a.cloud] |= {n for n, node in topo.nodes.items()
                                           if node.labels.get("ingress") == name}
    user_onset = detection.onset
    first_any = min((a.t for a in detection.anomalies), default=0.0)
    t0 = user_onset if user_onset is not None else first_any

    # for every workload, which of its direct dependents are suspects
    shared: dict[tuple[str, str], set[str]] = defaultdict(set)
    for (name, cloud), _ in groups.items():
        topo = topologies.get(cloud)
        base = workload_of_instance(name, workloads)
        if topo and base in topo.nodes:
            for up in topo.depends_on(base):
                shared[(up, cloud)].add(base)

    out = []
    for (name, cloud), anoms in groups.items():
        topo = topologies.get(cloud)
        onset = min(a.t for a in anoms)
        instances = sorted(troubled(anoms, workload_of_instance(name, workloads), workloads))
        base = workload_of_instance(name, workloads)
        kind = infer_kind(name, anoms, instances, replicas.get(base, 1))
        evidence = []

        # timing: on or before the users' onset is full marks, then it decays
        late = onset - t0
        timing = 1.0 if late <= 10 else math.exp(-(late - 10) / 45)
        evidence.append(f"first anomaly {late:+.0f}s from "
                        f"{'when users noticed' if user_onset is not None else 'the first anomaly'}")

        # direct evidence: what kind of things went wrong here
        # a pod that goes away takes all its metrics with it; only "no longer
        # answering scrapes" says something on its own
        signals = {a.signal for a in anoms
                   if "stopped reporting" not in a.detail or a.signal == "scrape_up"}
        direct = sum(DIRECT.get(s, 0.0) for s in signals)
        strength = min(sum(min(a.score, 20) for a in anoms if a.source != "log") / 20, 2.0)
        logs = sum(1 for a in anoms if a.source == "log")
        for a in sorted(anoms, key=lambda x: (x.t, -x.score))[:4]:
            evidence.append(f"{a.signal}: {a.detail[:110]}")

        # the map: does breaking this explain what users saw, and only that
        hurt = hurt_by_cloud.get(cloud, set())
        fp = footprint(name, cloud, topo)
        coverage = len(hurt & fp) / len(hurt) if hurt else 0.0
        spill = len(fp - hurt) / len(fp) if fp and hurt else 0.0
        if hurt:
            evidence.append(f"explains {len(hurt & fp)} of {len(hurt)} broken entry points"
                            + (f", would also break {len(fp - hurt)} that held" if fp - hurt else ""))

        # common cause: several things that need this went wrong together
        users = shared.get((base, cloud), set())
        common = min(len(users) - 1, 2) / 2 if len(users) >= 2 else 0.0
        if common:
            evidence.append(f"{len(users)} things that depend on it went wrong: "
                            + ", ".join(sorted(users)))

        # victims: needs a suspect that went wrong first, or that several
        # others needing it also point at
        victim = 0.0
        if topo and base in topo.nodes:
            for up in topo.depends_on(base):
                for (other, oc), oanoms in groups.items():
                    if oc != cloud or workload_of_instance(other, workloads) != up:
                        continue
                    first = min(a.t for a in oanoms) <= onset + 5
                    if first or len(shared.get((up, cloud), set())) >= 2:
                        victim = 1.0
                        evidence.append(f"depends on {other}, which "
                                        + ("went wrong first" if first else
                                           "other failing services depend on too"))
                        break
                if victim:
                    break

        # users were hurt, and nothing this one could break was among it: in
        # its own cloud, or because its cloud is one where nobody was hurt
        anyone_hurt = any(hurt_by_cloud.values())
        unrelated = 1.0 if (hurt and fp and not (hurt & fp)) or (anyone_hurt and not hurt) \
            else 0.0
        if unrelated:
            evidence.append("nothing users saw fail depends on it")

        score = (2.0 * timing + 1.0 * direct + 0.5 * strength + 0.1 * min(logs, 5)
                 + 2.0 * coverage + 1.5 * common - 0.7 * spill - 1.5 * unrelated - 2.5 * victim)
        out.append(Candidate(name, cloud, kind, round(score, 2), onset, instances, evidence, anoms))
    return sorted(out, key=lambda c: -c.score)


def replicas_from(series) -> dict[str, int]:
    """How many pods each statefulset has, from the pods its metrics name."""
    pods = defaultdict(set)
    for s in series:
        m = re.fullmatch(r"(.+)-(\d+)", s.component)
        if m:
            pods[m.group(1)].add(s.component)
    return {k: len(v) for k, v in pods.items()}


def load_topology(run_dir, cloud: str) -> Topology | None:
    """The map from before the fault: a cloud that went dark has no other, and
    a cut policy shouldn't change what the app is meant to talk to."""
    import json

    for name in (f"topology-before-{cloud}.json", f"topology-{cloud}.json"):
        p = run_dir / name
        if p.exists():
            return Topology.from_dict(json.loads(p.read_text()))
    return None


def rank_run(run_dir, cloud: str = "aws") -> tuple[Detection, list[Candidate]]:
    from tracer import detect
    from tracer.signals.collect import load

    d = detect.load_run(run_dir, cloud)
    sig = load(run_dir / "signals.json")
    topos = {c: load_topology(run_dir, c) for c in ("aws", "gcp")}
    return d, rank(d, topos, replicas_from(sig.series))


def matches(c: Candidate, truth: dict, cloud: str) -> bool:
    return c.name == truth["component"] and (c.cloud == cloud)
