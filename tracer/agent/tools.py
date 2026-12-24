"""What the investigator is allowed to look at. Everything here reads; nothing
changes the cluster. kubectl is limited to get, describe, logs and events,
and its output is cut short so one call can't flood the model."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from tracer.detect import Detection
from tracer.rank import Candidate
from tracer.topology import Topology

MAX_OUT = 3000
KUBECTL_VERBS = {"get", "describe", "logs", "events"}
NAME = re.compile(r"^[a-z0-9]([-a-z0-9./]*[a-z0-9])?$")


@dataclass
class Case:
    """Everything known about one incident, for the tools to read from."""

    run_id: str
    cloud: str
    detection: Detection
    suspects: list[Candidate]
    topologies: dict[str, Topology | None]
    kube: object | None = None  # live cluster access, or None when looking at an old run
    calls: list[dict] = field(default_factory=list)


def _cut(text: str) -> str:
    return text if len(text) <= MAX_OUT else text[:MAX_OUT] + f"\n... ({len(text) - MAX_OUT} more characters)"


def _t(case: Case, t: float) -> str:
    t0 = case.detection.onset or (case.detection.anomalies[0].t if case.detection.anomalies else t)
    return f"{t - t0:+.0f}s"


def suspects(case: Case) -> str:
    """The ranker's suspects, best first, with the evidence for each."""
    lines = []
    for i, c in enumerate(case.suspects[:6], 1):
        lines.append(f"{i}. {c.name} ({c.cloud}) kind={c.kind} score={c.score}")
        lines += [f"   - {e}" for e in c.evidence[:6]]
    return _cut("\n".join(lines) or "no suspects")


def timeline(case: Case, component: str = "", limit: int = 40) -> str:
    """Anomalies in time order, times relative to when users noticed. Give a
    component to see only its anomalies."""
    rows = [a for a in case.detection.anomalies
            if not component or component in (a.component, a.service)
            or a.component.startswith(component + "-")]
    out = [f"{_t(case, a.t)} {a.cloud} {a.source} {a.component} {a.signal}: {a.detail[:140]}"
           + (" [users]" if a.user_facing else "") for a in rows[:limit]]
    if len(rows) > limit:
        out.append(f"... {len(rows) - limit} more")
    return _cut("\n".join(out) or f"no anomalies for {component!r}")


def service_map(case: Case, component: str, cloud: str = "") -> str:
    """What a component depends on, what depends on it, what users would lose
    if it broke, and any blocked connections."""
    topo = case.topologies.get(cloud or case.cloud)
    if topo is None:
        return f"no service map for {cloud or case.cloud}"
    base = re.sub(r"-\d+$", "", component) if component not in topo.nodes else component
    if base not in topo.nodes:
        return f"{component} isn't in the map; it has {', '.join(sorted(topo.nodes))}"
    blocked = [f"{e.src} -> {e.dst}:{e.port}" for e in topo.blocked()]
    return "\n".join([
        f"{base}: {topo.nodes[base].kind} in namespace {topo.nodes[base].namespace}",
        f"depends on: {', '.join(topo.depends_on(base)) or 'nothing'}",
        f"depended on by: {', '.join(topo.dependents(base)) or 'nothing'}",
        f"if it broke, users would lose: {', '.join(n for n in topo.blast_radius(base) if n.startswith('ingress/')) or 'no entry point directly'}",
        f"blocked connections in this cloud right now: {', '.join(blocked) or 'none'}",
    ])


def changes(case: Case, component: str = "") -> str:
    """Rollouts, git syncs, config edits and deletions during the incident."""
    rows = [a for a in case.detection.anomalies if a.source == "change"
            and (not component or component in a.component or component in a.detail)]
    return _cut("\n".join(f"{_t(case, a.t)} {a.cloud} {a.component} {a.signal}: {a.detail}"
                          for a in rows) or "no changes recorded")


def logs(case: Case, component: str) -> str:
    """New or much more frequent error log patterns from one component."""
    rows = [a for a in case.detection.anomalies if a.source == "log"
            and (a.component == component or a.component.startswith(component + "-"))]
    return _cut("\n".join(f"{_t(case, a.t)} {a.cloud} {a.detail}" for a in rows[:15])
                or f"no new error patterns from {component}")


def kubectl(case: Case, verb: str, resource: str, namespace: str = "", cloud: str = "") -> str:
    """Read the live cluster: verb is get, describe, logs or events."""
    if case.kube is None:
        return "this is a recorded incident; the live cluster isn't available"
    if verb not in KUBECTL_VERBS:
        return f"only {', '.join(sorted(KUBECTL_VERBS))} are allowed"
    if not NAME.match(resource) or (namespace and not NAME.match(namespace)):
        return "resource and namespace must be plain kubernetes names"
    args = ["-n", namespace] if namespace else ["-A"]
    if verb == "events":
        cmd = [*args, "get", "events", "--sort-by=.lastTimestamp"]
    elif verb == "logs":
        cmd = [*args, "logs", resource, "--tail=60", "--all-containers"]
    else:
        cmd = [*args, verb, resource]
    try:
        return _cut(case.kube.kubectl(cloud or case.cloud, *cmd))
    except Exception as e:  # noqa: BLE001
        return f"kubectl failed: {e}"[:500]


TOOLS = {
    "suspects": (suspects, {}),
    "timeline": (timeline, {"component": "a component or service name, or empty for all"}),
    "service_map": (service_map, {"component": "a workload, e.g. postgres or conveyor-api",
                                  "cloud": "aws or gcp, empty for the incident's cloud"}),
    "changes": (changes, {"component": "optional: only changes to this component"}),
    "logs": (logs, {"component": "a workload or pod name"}),
    "kubectl": (kubectl, {"verb": "get, describe, logs or events",
                          "resource": "e.g. pods, deployment/ledger, pod/postgres-0",
                          "namespace": "e.g. ledger, conveyor, data, raft-kv",
                          "cloud": "aws or gcp"}),
}
REQUIRED = {"service_map": ["component"], "logs": ["component"],
            "kubectl": ["verb", "resource"]}


VERDICT_FIELDS = {
    "cause": "the component that broke first, exactly as named in the suspects, timeline or map",
    "cloud": "aws or gcp",
    "kind": "bad_release, bad_config, oom, cpu_throttle, frozen, quorum_loss, network_cut, down or unknown",
    "confidence": "high, medium or low",
    "evidence": "short facts from the tools that support the cause, one per line",
    "ruled_out": "other suspects and why they aren't the cause, one per line",
    "next_steps": "what the on-call engineer should do now, most urgent first, one per line",
    "summary": "two sentences for the incident channel",
}
LISTS = ("evidence", "ruled_out", "next_steps")


def verdict_schema() -> dict:
    """Some models would rather hand in their answer as a tool call than as
    text; this gives them one to call."""
    props = {k: ({"type": "array", "items": {"type": "string"}, "description": v} if k in LISTS
                 else {"type": "string", "description": v}) for k, v in VERDICT_FIELDS.items()}
    return {"type": "function", "function": {
        "name": "verdict", "description": "Give the final answer. Call this once, last.",
        "parameters": {"type": "object", "properties": props,
                       # only the cause is required: groq turns away a call that leaves
                       # out a required field, and an honest "I don't know what kind"
                       # shouldn't cost the whole answer
                       "required": ["cause"]}}}


def schemas() -> list[dict]:
    """The tools in the shape OpenAI-compatible chat apis (groq included) take."""
    out = [verdict_schema()]
    for name, (fn, params) in TOOLS.items():
        out.append({"type": "function", "function": {
            "name": name, "description": (fn.__doc__ or "").strip(),
            "parameters": {"type": "object",
                           "properties": {k: {"type": "string", "description": v}
                                          for k, v in params.items()},
                           "required": REQUIRED.get(name, [])}}})
    return out


def call(case: Case, name: str, arguments: str | dict) -> str:
    try:
        args = json.loads(arguments) if isinstance(arguments, str) else dict(arguments or {})
    except ValueError:
        return "arguments must be json"
    if name not in TOOLS:
        return f"no tool called {name}; have {', '.join(TOOLS)}"
    fn, params = TOOLS[name]
    args = {k: str(v) for k, v in args.items() if k in params}
    try:
        result = fn(case, **args)
    except TypeError as e:
        result = f"bad arguments: {e}"
    case.calls.append({"tool": name, "args": args, "result": result})
    return result
