"""The investigator: a model that checks the ranker's suspects before
anyone acts on them.

The ranker is fast and every point of its score can be read back, but it
only knows the patterns it was written with. The investigator starts from
the ranker's list and then does what an engineer would do next: read the
timeline, look at the map, check what changed, read the logs, and if the
cluster is live, look at it directly. Then it commits to one cause, with the
evidence and what to do about it.

Guard rails:
  - the tools only read. kubectl is get, describe, logs and events
  - at most MAX_TOOL_CALLS tool calls, then it has to answer
  - the verdict has to name something that exists and a kind tracer knows;
    if it doesn't, or the model is down or slow, tracer falls back to the
    ranker's answer and says so
  - every step is written to runs/<id>/investigation.json
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, StateGraph

from tracer.agent import tools
from tracer.agent.models import ModelError
from tracer.agent.tools import Case

MAX_TOOL_CALLS = 8
KINDS = ["bad_release", "bad_config", "oom", "cpu_throttle", "frozen", "quorum_loss",
         "network_cut", "down", "unknown"]

SYSTEM = f"""You are the on-call engineer's investigator for a platform that runs a payments
ledger, a job queue (conveyor) and a raft key value store on two kubernetes clusters, aws and
gcp, with shared postgres, a ledger database (ledgerdb) and kafka in the data namespace.

An incident is in progress. A ranker has already listed suspects with evidence. Your job is
to check them and name the one thing that broke first: the cause, not the services that
suffered from it. Services that depend on a broken database all log errors about it; they
are victims. Something that changed just before users noticed deserves a hard look. A
suspect in a cloud where no user was hurt is usually background noise.

Start with the suspects tool. Use the other tools to confirm or rule out the top suspects.
You have at most {MAX_TOOL_CALLS} tool calls. Be quick: an engineer is waiting.

Then give your answer with the verdict tool, or as only a json object with no prose around it:
{{"cause": "<component, exactly as named in the suspects, timeline or map: e.g. postgres,
conveyor-api, netpol/conveyor, raft-kv, raft-kv-0, cloud>",
"cloud": "aws or gcp",
"kind": one of {KINDS},
"confidence": "high, medium or low",
"evidence": ["short facts from the tools that support the cause"],
"ruled_out": ["other suspects and why they aren't the cause"],
"next_steps": ["what the on-call engineer should do now, most urgent first"],
"summary": "two sentences for the incident channel"}}"""


class State(TypedDict):
    messages: list[dict]
    tool_calls: int
    raw: str | None
    error: str | None


def build(model, case: Case):
    """The loop as a graph: think -> (act -> think)* -> done."""
    schema = tools.schemas()

    def think(state: State) -> State:
        msgs = state["messages"]
        if state["tool_calls"] >= MAX_TOOL_CALLS:
            msgs = msgs + [{"role": "user",
                            "content": "That's all the tool calls. Give the verdict now."}]
        try:
            final = [tools.verdict_schema()]
            reply = model.complete(msgs, final if state["tool_calls"] >= MAX_TOOL_CALLS else schema)
        except ModelError as e:
            return {**state, "error": str(e)}
        # the answer handed in as a tool call ("json" is what some models
        # call it when there's no such tool)
        for c in reply["tool_calls"]:
            if c["name"] in ("verdict", "json"):
                return {**state, "raw": c["arguments"] or "{}"}
        if reply["tool_calls"] and state["tool_calls"] < MAX_TOOL_CALLS:
            msg = {"role": "assistant", "content": reply["content"] or "", "tool_calls": [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": c["arguments"]}}
                for c in reply["tool_calls"]]}
            return {**state, "messages": state["messages"] + [msg]}
        return {**state, "raw": reply["content"] or ""}

    def act(state: State) -> State:
        last = state["messages"][-1]
        out, n = [], state["tool_calls"]
        for c in last["tool_calls"]:
            result = tools.call(case, c["function"]["name"], c["function"]["arguments"])
            out.append({"role": "tool", "tool_call_id": c["id"], "content": result})
            n += 1
        return {**state, "messages": state["messages"] + out, "tool_calls": n}

    def route(state: State) -> str:
        if state["error"] or state["raw"] is not None:
            return "done"
        return "act"

    g = StateGraph(State)
    g.add_node("think", think)
    g.add_node("act", act)
    g.set_entry_point("think")
    g.add_conditional_edges("think", route, {"act": "act", "done": END})
    g.add_edge("act", "think")
    return g.compile()


def parse(raw: str) -> dict | None:
    """The json object in the model's answer, if there is one."""
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return None
    try:
        v = json.loads(m.group(0))
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def known(case: Case) -> set[str]:
    names = {"cloud"} | {c.name for c in case.suspects}
    names |= {a.component for a in case.detection.anomalies}
    for topo in case.topologies.values():
        if topo:
            names |= set(topo.nodes) | {f"netpol/{n.namespace}" for n in topo.nodes.values()}
    return names


def validate(v: dict | None, case: Case) -> tuple[dict | None, str | None]:
    if v is None:
        return None, "the answer wasn't a json object"
    if v.get("cause") not in known(case):
        return None, f"cause {v.get('cause')!r} isn't anything in this incident"
    v.setdefault("kind", "unknown")
    if v.get("kind") not in KINDS:
        return None, f"kind {v.get('kind')!r} isn't one tracer knows"
    if v.get("cloud") not in ("aws", "gcp"):
        v["cloud"] = case.cloud
    for k in ("evidence", "ruled_out", "next_steps"):
        if not isinstance(v.get(k), list):
            v[k] = []
    return v, None


def from_ranker(case: Case, why: str) -> dict:
    top = case.suspects[0] if case.suspects else None
    return {"cause": top.name if top else "unknown", "cloud": top.cloud if top else case.cloud,
            "kind": top.kind if top else "unknown", "confidence": "low",
            "evidence": top.evidence if top else [], "ruled_out": [], "next_steps": [],
            "summary": f"The investigator couldn't finish ({why}); this is the ranker's top suspect.",
            "fallback": True}


def investigate(case: Case, model, out: Path | None = None, budget_s: float = 120) -> dict:
    start = time.time()
    record: dict = {"run_id": case.run_id, "model": getattr(model, "name", "?")}
    state: State = {"messages": [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Incident on run {case.run_id}. Users were "
                                    + ("hurt." if case.detection.onset else
                                       "not visibly hurt, but anomalies were detected.")},
    ], "tool_calls": 0, "raw": None, "error": None}
    try:
        final = build(model, case).invoke(state, {"recursion_limit": 2 * MAX_TOOL_CALLS + 6})
    except Exception as e:  # noqa: BLE001  (anything the model or graph throws: fall back)
        final = {**state, "error": f"{type(e).__name__}: {e}"}
    took = time.time() - start
    if final.get("error"):
        verdict = from_ranker(case, final["error"])
    elif took > budget_s:
        verdict = from_ranker(case, f"took {took:.0f}s, over the {budget_s:.0f}s budget")
    else:
        verdict, why = validate(parse(final.get("raw")), case)
        if verdict is None:
            verdict = from_ranker(case, why)
        else:
            verdict["fallback"] = False
    record.update({"seconds": round(took, 1), "tool_calls": case.calls, "raw": final.get("raw"),
                   "error": final.get("error"), "verdict": verdict})
    if out:
        out.write_text(json.dumps(record, indent=1, default=str))
    return verdict
