"""The evaluation: how often tracer names the real cause, on runs it has
never seen.

Every fault is injected several times, in a shuffled order, each run on a
lab that was healthy when it started. Then every run is graded:

  - top-1: the ranker's first suspect is the thing that broke
  - top-3: it's among the first three
  - kind: the first suspect is right and so is what tracer says happened to it
  - lead: how long before users noticed the cause's first evidence showed up
    (negative is earlier; for faults users never feel, there's no lead)
  - the investigator, when a model is configured: the same, for its verdict

Nothing in the ranker is changed while an evaluation runs, and runs used to
build tracer are never mixed in: an evaluation only grades its own runs.
"""

from __future__ import annotations

import json
import random
import statistics
import time
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from tracer import rank, runs


@dataclass
class Grade:
    run_id: str
    fault: str
    truth: str
    users_hurt: bool
    answer: str
    rank: int | None  # where the truth came in the ranker's list
    kind_ok: bool
    lead_s: float | None
    rank_ms: float
    agent_answer: str | None = None
    agent_ok: bool | None = None
    agent_kind_ok: bool | None = None
    agent_fallback: bool | None = None
    agent_s: float | None = None
    agent_tool_calls: int | None = None
    baselines: dict | None = None  # strategy -> was its answer right
    first_right_s: float | None = None  # replayed: when tracer's answer became right and stayed
    replay_from: str = ""


def saved_verdict(run_dir: Path) -> tuple[dict, dict] | None:
    """An investigation already on disk: (verdict, record). Free model tiers
    allow a few dozen investigations a day, so grading reuses them rather
    than asking again. One cut short by a rate limit doesn't count."""
    p = run_dir / "investigation.json"
    if not p.exists():
        return None
    rec = json.loads(p.read_text())
    if "429" in (rec.get("error") or "") or "rate limit" in (rec.get("error") or "").lower():
        return None
    return rec["verdict"], rec


def grade(run: runs.Run, run_dir: Path, model=None, saved_only: bool = False) -> Grade:
    start = time.perf_counter()
    det, cands = rank.rank_run(run_dir, run.cloud)
    rank_ms = (time.perf_counter() - start) * 1000
    pos = next((i for i, c in enumerate(cands, 1) if rank.matches(c, run.truth, run.cloud)), None)
    top = cands[0] if cands else None
    truth_hit = cands[pos - 1] if pos else None
    lead = None
    if truth_hit and det.onset is not None:
        lead = round(truth_hit.onset - det.onset, 1)
    g = Grade(run.id, run.fault, f"{run.truth['component']}/{run.truth['kind']}",
              det.onset is not None, f"{top.name}/{top.kind}" if top else "-", pos,
              bool(pos == 1 and top.kind == run.truth["kind"]), lead, round(rank_ms, 1))

    from tracer import baselines, replay
    from tracer.signals.collect import load

    topos_b = {c: rank.load_topology(run_dir, c) for c in ("aws", "gcp")}
    workloads = {n for t in topos_b.values() if t for n in t.nodes}
    reps = rank.replicas_from(load(run_dir / "signals.json").series)
    g.baselines = {name: bool(ans and ans[0] == run.truth["component"] and ans[1] == run.cloud)
                   for name, ans in baselines.all_baselines(det, workloads, reps).items()}
    rp = replay.replay(run, run_dir)
    g.first_right_s, g.replay_from = rp.first_right, rp.reference
    saved = saved_verdict(run_dir) if (model is not None or saved_only) else None
    if saved is not None:
        v, rec = saved
        g.agent_s, n_calls = rec.get("seconds"), len(rec.get("tool_calls") or [])
    elif model is not None and not saved_only:
        from tracer.agent import investigator
        from tracer.agent.tools import Case

        topos = {c: rank.load_topology(run_dir, c) for c in ("aws", "gcp")}
        case = Case(run.id, run.cloud, det, cands, topos)
        t = time.perf_counter()
        v = investigator.investigate(case, model, run_dir / "investigation.json")
        g.agent_s = round(time.perf_counter() - t, 1)
        n_calls = len(case.calls)
    else:
        v = None
    if v is not None:
        g.agent_answer = f"{v['cause']}/{v['kind']}"
        g.agent_ok = v["cause"] == run.truth["component"] and v["cloud"] == run.cloud
        g.agent_kind_ok = g.agent_ok and v["kind"] == run.truth["kind"]
        g.agent_fallback = bool(v.get("fallback"))
        g.agent_tool_calls = n_calls
    return g


def plan(faults: list[str], repeat: int, seed: int) -> list[str]:
    order = [f for _ in range(repeat) for f in faults]
    random.Random(seed).shuffle(order)
    return order


def run_all(inject_one, faults: list[str], repeat: int, seed: int, log=print,
            skip: int = 0) -> list[str]:
    """Inject every fault `repeat` times in a shuffled order; returns run ids.
    skip resumes an evaluation that was cut off: the order comes from the
    seed, so the first `skip` entries are the ones already done."""
    from tracer import lab

    order = plan(faults, repeat, seed)
    ids = []
    for i, fault in enumerate(order, 1):
        if i <= skip:
            continue
        if not lab.ready(log):
            log(f"lab not healthy, skipping {fault}")
            continue
        log(f"[{i}/{len(order)}] {fault}")
        run_id = inject_one(fault)
        if run_id:
            ids.append(run_id)
    lab.repair_ledger(log)
    return ids


def summarise(grades: list[Grade]) -> dict:
    def block(gs: list[Grade]) -> dict:
        n = len(gs)
        leads = [g.lead_s for g in gs if g.lead_s is not None]
        out = {"runs": n,
               "top1": sum(g.rank == 1 for g in gs), "top3": sum(bool(g.rank) and g.rank <= 3 for g in gs),
               "kind": sum(g.kind_ok for g in gs),
               "median_lead_s": statistics.median(leads) if leads else None,
               "median_rank_ms": statistics.median(g.rank_ms for g in gs) if gs else None}
        for b in ("earliest", "loudest", "last change"):
            out[f"base_{b}"] = sum(bool(g.baselines and g.baselines.get(b)) for g in gs)
        hurt = [g.first_right_s for g in gs if g.replay_from == "users noticing"
                and g.first_right_s is not None]
        out["median_first_right_s"] = statistics.median(hurt) if hurt else None
        out["never_settled"] = sum(g.first_right_s is None for g in gs)
        agent = [g for g in gs if g.agent_answer is not None]
        if agent:
            out.update({"agent_runs": len(agent), "agent_top1": sum(bool(g.agent_ok) for g in agent),
                        "agent_kind": sum(bool(g.agent_kind_ok) for g in agent),
                        "agent_fallbacks": sum(bool(g.agent_fallback) for g in agent),
                        "agent_median_s": statistics.median(g.agent_s for g in agent if g.agent_s)})
        return out

    by = defaultdict(list)
    for g in grades:
        by[g.fault].append(g)
    return {"overall": block(grades), "faults": {f: block(gs) for f, gs in sorted(by.items())}}


def write(grades: list[Grade], summary: dict, out_dir: Path, note: str = "") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "eval.json").write_text(json.dumps(
        {"summary": summary, "runs": [asdict(g) for g in grades]}, indent=1))
    o = summary["overall"]
    agent = "agent_runs" in o
    lines = ["# Evaluation", "",
             f"{o['runs']} fresh runs, every fault injected on a healthy lab, graded against what "
             "was actually broken. None of these runs were used to build or tune tracer.", ""]
    if note:
        lines += [note, ""]
    head = "| Fault | Runs | Right first | In top 3 | Kind right | Cause seen vs users |"
    sep = "|---|---|---|---|---|---|"
    if agent:
        head += " Investigator right | Investigator time |"
        sep += "---|---|"
    lines += [head, sep]

    def row(name, b):
        lead = "-" if b["median_lead_s"] is None else f"{b['median_lead_s']:+.0f}s"
        r = (f"| {name} | {b['runs']} | {b['top1']}/{b['runs']} | {b['top3']}/{b['runs']} | "
             f"{b['kind']}/{b['runs']} | {lead} |")
        if agent:
            r += (f" {b.get('agent_top1', 0)}/{b.get('agent_runs', 0)} | "
                  f"{b.get('agent_median_s', 0):.0f}s |")
        return r

    for f, b in summary["faults"].items():
        lines.append(row(f, b))
    lines.append(row("**all**", o))
    lines += ["", "\"Cause seen vs users\" is the median time between users first noticing and the "
              "first evidence on the real cause; negative means tracer had evidence before users "
              "felt anything. Faults users never feel have no value there.", "",
              f"Ranking one incident takes {o['median_rank_ms']:.0f} ms (median).", "",
              "## Against simple strategies", "",
              "The same suspects, chosen the obvious ways: whatever went wrong first, "
              "whatever has the most anomalies, or the most recent change before users noticed.",
              "", "| Fault | tracer | Earliest | Loudest | Last change |", "|---|---|---|---|---|"]
    for f, b in list(summary["faults"].items()) + [("**all**", o)]:
        lines.append(f"| {f} | {b['top1']}/{b['runs']} | {b['base_earliest']}/{b['runs']} | "
                     f"{b['base_loudest']}/{b['runs']} | {b['base_last change']}/{b['runs']} |")
    lines += ["", "## How soon it knew", "",
              "Each incident replayed as if tracer were watching live, seeing only what had "
              "happened so far, ranking again every 15 seconds. The time is when its first "
              "answer became the real cause and stayed that way, counted from when users "
              "noticed (from the first anomaly for faults users never felt).", "",
              "| Fault | Right and settled, per run |", "|---|---|"]
    by_fault = defaultdict(list)
    for g in grades:
        by_fault[g.fault].append(g)
    for f, gs in sorted(by_fault.items()):
        cells = ", ".join("never" if g.first_right_s is None else f"{g.first_right_s:+.0f}s"
                          for g in gs)
        lines.append(f"| {f} | {cells} |")
    if o.get("median_first_right_s") is not None:
        lines += ["", f"Median, when users were hurt: {o['median_first_right_s']:+.0f}s after they "
                      "noticed. Network faults look slow here: the blocked connection is only "
                      "known at the end of the window when replaying, not live."]
    lines += ["", "## What this doesn't show", "",
              "- These are ten kinds of fault in a lab tracer was built alongside. A fault it has "
              "no pattern for (a slow memory leak, a bad dependency upgrade, two faults at once) "
              "would test it in ways these runs don't.",
              "- One fault at a time, on a quiet platform with steady synthetic traffic. Real "
              "incidents arrive on top of noise; the only noise here is what the platform makes "
              "by itself (like the gcp ledger's standby errors, which tracer has to ignore).",
              "- A small sample per fault. A miss rate of one in twenty would not show up reliably.",
              "",
              "## Every run", "",
              "| Run | Fault | Truth | tracer's answer | Rank |" + (" Investigator |" if agent else ""),
              "|---|---|---|---|---|" + ("---|" if agent else "")]
    for g in grades:
        lines.append(f"| {g.run_id} | {g.fault} | {g.truth} | {g.answer} | {g.rank or '-'} |"
                     + (f" {g.agent_answer}{' (fallback)' if g.agent_fallback else ''} |" if agent else ""))
    p = out_dir / "eval.md"
    p.write_text("\n".join(lines) + "\n")
    return p
