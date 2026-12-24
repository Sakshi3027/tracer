import json

import pytest

from tracer.agent import investigator, tools
from tracer.agent.models import ModelError, Scripted
from tracer.agent.tools import Case
from tracer.detect import Anomaly, Detection
from tracer.rank import Candidate
from tracer.topology import Edge, Node, Topology


def case(kube=None):
    nodes = {"conveyor-api": Node("conveyor-api", "conveyor", "conveyor", "Rollout"),
             "postgres": Node("postgres", "data", "data", "StatefulSet"),
             "ingress/conveyor.orbit.local": Node("ingress/conveyor.orbit.local", "conveyor",
                                                  "conveyor", "Ingress")}
    topo = Topology("aws", nodes, [Edge("ingress/conveyor.orbit.local", "conveyor-api", "http", "ingress"),
                                   Edge("conveyor-api", "postgres", "5432", "env DATABASE_URL")])
    det = Detection("r1", 100.0, [
        Anomaly(100, "aws", "conveyor", "users/enqueue", "user_error_rate", "user", "rose", 50, True),
        Anomaly(98, "aws", "conveyor", "conveyor-api", "log:error", "log", "pool timed out", 8),
        Anomaly(104, "aws", "data", "postgres-0", "Unhealthy", "k8s", "Readiness probe errored", 8),
    ])
    sus = [Candidate("postgres", "aws", "frozen", 4.0, 104, ["postgres-0"], ["3 dependents failed"]),
           Candidate("conveyor-api", "aws", "unknown", 1.0, 98, [], ["depends on postgres"])]
    return Case("r1", "aws", det, sus, {"aws": topo, "gcp": None}, kube)


VERDICT = {"cause": "postgres", "cloud": "aws", "kind": "frozen", "confidence": "high",
           "evidence": ["readiness probe errored"], "ruled_out": ["conveyor-api: a victim"],
           "next_steps": ["check postgres-0"], "summary": "postgres hung."}


def test_the_agent_uses_tools_then_answers(tmp_path):
    model = Scripted([{"tool": "suspects"}, {"tool": "service_map", "args": {"component": "postgres"}},
                      {"content": "here you go: " + json.dumps(VERDICT)}])
    v = investigator.investigate(case(), model, tmp_path / "inv.json")
    assert v["cause"] == "postgres" and v["fallback"] is False
    rec = json.loads((tmp_path / "inv.json").read_text())
    assert [c["tool"] for c in rec["tool_calls"]] == ["suspects", "service_map"]
    assert "depended on by: conveyor-api" in rec["tool_calls"][1]["result"]
    # the tool results went back to the model
    assert any(m["role"] == "tool" for m in model.seen[-1])


def test_the_tool_call_cap_forces_an_answer():
    replies = [{"tool": "timeline"}] * (investigator.MAX_TOOL_CALLS + 3)
    model = Scripted(replies[: investigator.MAX_TOOL_CALLS] + [{"content": json.dumps(VERDICT)}])
    c = case()
    v = investigator.investigate(c, model)
    assert len(c.calls) == investigator.MAX_TOOL_CALLS and v["cause"] == "postgres"
    assert "all the tool calls" in model.seen[-1][-1]["content"]


def test_the_answer_can_come_as_a_tool_call():
    # gpt-oss likes to call a tool for its answer, sometimes one called "json"
    for name in ("verdict", "json"):
        v = investigator.investigate(case(), Scripted([{"tool": "suspects"},
                                                       {"tool": name, "args": VERDICT}]))
        assert v["cause"] == "postgres" and v["fallback"] is False


@pytest.mark.parametrize("answer,why", [
    ("I think it's the database", "json"),
    (json.dumps({**VERDICT, "cause": "the-mainframe"}), "isn't anything"),
    (json.dumps({**VERDICT, "kind": "gremlins"}), "kind"),
])
def test_bad_answers_fall_back_to_the_ranker(answer, why):
    v = investigator.investigate(case(), Scripted([{"content": answer}]))
    assert v["fallback"] is True and v["cause"] == "postgres" and why in v["summary"]


def test_a_model_that_is_down_falls_back():
    class Down:
        name = "down"

        def complete(self, *_):
            raise ModelError("groq unreachable")

    v = investigator.investigate(case(), Down())
    assert v["fallback"] and "unreachable" in v["summary"]


def test_kubectl_only_reads():
    class Kube:
        def __init__(self):
            self.cmds = []

        def kubectl(self, cloud, *args):
            self.cmds.append(args)
            return "pod/postgres-0 Running"

    k = Kube()
    c = case(k)
    assert "only" in tools.call(c, "kubectl", {"verb": "delete", "resource": "pod/postgres-0"})
    assert "plain" in tools.call(c, "kubectl", {"verb": "get", "resource": "pods; rm -rf /"})
    assert "Running" in tools.call(c, "kubectl", {"verb": "describe", "resource": "pod/postgres-0",
                                                  "namespace": "data"})
    assert k.cmds == [("-n", "data", "describe", "pod/postgres-0")]
    assert "recorded incident" in tools.call(case(None), "kubectl", {"verb": "get", "resource": "pods"})


def test_tool_schemas_are_openai_shaped():
    s = tools.schemas()
    assert {x["function"]["name"] for x in s} == set(tools.TOOLS) | {"verdict"}
    assert all(x["type"] == "function" and "parameters" in x["function"] for x in s)


def test_long_tool_output_is_cut():
    class Kube:
        def kubectl(self, cloud, *a):
            return "x" * 10000
    out = tools.call(case(Kube()), "kubectl", {"verb": "logs", "resource": "pod/a", "namespace": "data"})
    assert len(out) < tools.MAX_OUT + 100 and "more characters" in out


def test_a_verdict_without_a_kind_is_still_an_answer():
    v = investigator.investigate(case(), Scripted([{"tool": "verdict", "args": {"cause": "postgres", "cloud": "aws"}}]))
    assert (v["cause"], v["kind"], v["fallback"]) == ("postgres", "unknown", False)
