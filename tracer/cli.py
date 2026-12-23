import argparse
import fcntl
import os
import sys
import time
from pathlib import Path

from tracer import detect, faults, load, rank, runs, topology
from tracer.kube import Kube
from tracer.signals import changes, collect, kube_events

RUNS = Path("runs")


def users(base: str, kube_cfg: str | None, cloud: str):
    out = [load.ConveyorUser(base), load.HelloUser(base)]
    try:
        from tracer.raftuser import RaftUser
        out.append(RaftUser(cloud, kube_cfg))
    except ImportError:
        print("no grpcio, so no raft-kv traffic (pip install tracer[raft])", file=sys.stderr)
    token = os.environ.get("LEDGER_ADMIN_TOKEN")
    if token:
        ledger = load.LedgerUser.setup(base, token, cloud, kube_cfg)
        out += [ledger, ledger.feed_reader()]
    else:
        print("no LEDGER_ADMIN_TOKEN, so no ledger traffic", file=sys.stderr)
    return out


def inject(a) -> int:
    # one fault at a time: two at once make both runs worthless, since
    # neither one's signals can be told apart from the other's
    RUNS.mkdir(exist_ok=True)
    lock = (RUNS / ".lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another tracer inject is running; one fault at a time", file=sys.stderr)
        return 2
    kube = Kube(a.kubeconfig)
    fault = faults.get(a.fault)
    print(f"injecting {fault.name} on {a.cloud}: {fault.summary}")
    traffic = None
    state = {}

    def before(run):
        nonlocal traffic
        if not a.no_traffic:
            traffic = load.Traffic(users(a.base, a.kubeconfig, a.cloud),
                                   RUNS / run.id / "traffic.jsonl").start()
        state["start"] = time.time()
        print(f"run {run.id}: {a.warmup:.0f}s of normal traffic first")
        time.sleep(a.warmup)
        up = [c for c in collect.CLOUDS if collect.reachable(kube, c)]
        state["baselines"] = {c: changes.snapshot(kube, c) for c in up}
        state["events"] = {c: kube_events.snapshot(kube, c, time.time()) for c in up}
        # the map as it was before: a cloud that goes dark still has one
        for c in up:
            topology.save(topology.build(kube, c), RUNS / run.id / f"topology-before-{c}.json")

    def broken(run):
        sig = collect.collect(kube, run.id, state["start"], time.time(),
                              state["baselines"], Path(a.router_log) if a.router_log else None,
                              state["events"])
        collect.save(sig, RUNS / run.id / "signals.json")
        for c in collect.CLOUDS:
            if collect.reachable(kube, c):
                topology.save(topology.build(kube, c), RUNS / run.id / f"topology-{c}.json")
        print(f"collected {len(sig.events)} events and {len(sig.series)} series"
              + (f", {len(sig.errors)} collector errors" if sig.errors else ""))

    try:
        run = runs.execute(fault, kube, a.cloud, a.hold, RUNS / "runs.jsonl",
                           before=before, broken=None if a.no_collect else broken)
    finally:
        if traffic:
            traffic.stop()
    for e in run.revert_errors:
        print(f"could not undo: {e}", file=sys.stderr)
    print(f"run {run.id} done, broken for {run.reverted_at - run.injected_at:.0f}s")
    return 1 if run.revert_errors else 0


def find_run(prefix: str):
    matches = [r for r in runs.load(RUNS / "runs.jsonl") if r.id.startswith(prefix)]
    if len(matches) != 1:
        raise SystemExit(f"{len(matches)} runs match {prefix!r}")
    return matches[0]


def show_detection(a) -> int:
    run = find_run(a.run)
    d = detect.load_run(RUNS / run.id, run.cloud)
    detect.save(d, RUNS / run.id / "anomalies.json")
    t0 = d.onset or (d.anomalies[0].t if d.anomalies else 0)
    print(f"run {run.id}: {len(d.anomalies)} anomalies, "
          + ("users noticed nothing" if d.onset is None else "times are from when users noticed"))
    shown_logs: dict[str, int] = {}
    for x in d.anomalies:
        if x.source == "log" and not a.all:
            shown_logs[x.component] = shown_logs.get(x.component, 0) + 1
            if shown_logs[x.component] > 2:
                continue  # the first two templates per component say enough
        flag = "*" if x.user_facing else " "
        print(f"{x.t - t0:+6.0f}s {flag} {x.cloud} {x.source:7} {x.component:28} "
              f"{x.signal:18} {x.detail[:90]}")
    return 0


def show_rank(a) -> int:
    run = find_run(a.run)
    d, cands = rank.rank_run(RUNS / run.id, run.cloud)
    print(f"run {run.id}: {len(d.anomalies)} anomalies, {len(cands)} suspects")
    for i, c in enumerate(cands[: a.top], 1):
        what = f"{c.name} ({c.cloud})" + (f" [{', '.join(c.instances)}]" if c.instances else "")
        print(f"\n{i}. {what}: {c.kind.replace('_', ' ')}   score {c.score}")
        for e in c.evidence:
            print(f"   - {e}")
    return 0


def show_investigation(a) -> int:
    from tracer.agent import investigator, models
    from tracer.agent.tools import Case

    run = find_run(a.run)
    d, cands = rank.rank_run(RUNS / run.id, run.cloud)
    topos = {c: rank.load_topology(RUNS / run.id, c) for c in collect.CLOUDS}
    case = Case(run.id, run.cloud, d, cands, topos, Kube(a.kubeconfig) if a.live else None)
    try:
        model = models.default()
    except models.ModelError as e:
        print(f"{e}: using the ranker's answer", file=sys.stderr)
        model = None
    if model is None:
        v = investigator.from_ranker(case, "no model configured")
    else:
        print(f"investigating with {model.name}...", file=sys.stderr)
        v = investigator.investigate(case, model, RUNS / run.id / "investigation.json")
    for c in case.calls:
        print(f"  > {c['tool']}({', '.join(f'{k}={v!r}' for k, v in c['args'].items())})",
              file=sys.stderr)
    print(f"\ncause: {v['cause']} ({v['cloud']}), {v['kind'].replace('_', ' ')}, "
          f"confidence {v.get('confidence', '?')}" + ("  [ranker fallback]" if v.get("fallback") else ""))
    print(f"\n{v.get('summary', '')}")
    for title, key in (("evidence", "evidence"), ("ruled out", "ruled_out"),
                       ("next steps", "next_steps")):
        if v.get(key):
            print(f"\n{title}:")
            for x in v[key]:
                print(f"  - {x}")
    return 0


def run_eval(a) -> int:
    import json as _json

    from tracer import evaluate

    if a.grade_only:
        session = _json.loads(Path(a.grade_only).read_text())
    else:
        if a.resume:
            path = Path(a.resume)
            session = _json.loads(path.read_text())
            faults_ = session["faults"]
            print(f"resuming after {len(session['runs'])} runs")
        else:
            faults_ = a.faults or list(faults.CATALOG)
            started = time.strftime("%Y%m%d-%H%M%S")
            session = {"started": started, "repeat": a.repeat, "seed": a.seed,
                       "faults": faults_, "runs": []}
            path = RUNS / f"eval-{started}.json"

        def inject_one(fault: str) -> str | None:
            ns = argparse.Namespace(fault=fault, cloud="aws", hold=a.hold, warmup=a.warmup,
                                    base=a.base, router_log=a.router_log, no_traffic=False,
                                    no_collect=False, kubeconfig=a.kubeconfig)
            before = {r.id for r in runs.load(RUNS / "runs.jsonl")}
            inject(ns)
            new = [r.id for r in runs.load(RUNS / "runs.jsonl") if r.id not in before]
            if new:
                session["runs"].append(new[0])
                path.write_text(_json.dumps(session))  # after every run, so a crash loses nothing
            return new[0] if new else None

        evaluate.run_all(inject_one, faults_, session["repeat"], session["seed"],
                         skip=len(session["runs"]))
        print(f"session saved to {path}")
    model = None
    if a.agent:
        from tracer.agent import models
        model = models.default()
    by_id = {r.id: r for r in runs.load(RUNS / "runs.jsonl")}
    grades = [evaluate.grade(by_id[i], RUNS / i, model, a.agent_saved) for i in session["runs"]
              if i in by_id and (RUNS / i / "signals.json").exists()]
    summary = evaluate.summarise(grades)
    out = evaluate.write(grades, summary, Path(a.out))
    o = summary["overall"]
    print(f"{o['runs']} runs: right first {o['top1']}, top 3 {o['top3']}, kind {o['kind']} -> {out}")
    return 0


def show_score(a) -> int:
    rows, seen = [], a.since is None
    for run in runs.load(RUNS / "runs.jsonl"):
        if not seen:
            seen = run.id.startswith(a.since)
            continue
        if not (RUNS / run.id / "topology-before-aws.json").exists():
            continue  # from before tracer kept maps
        _, cands = rank.rank_run(RUNS / run.id, run.cloud)
        pos = next((i for i, c in enumerate(cands, 1) if rank.matches(c, run.truth, run.cloud)), None)
        kind_ok = bool(cands) and pos == 1 and cands[0].kind == run.truth["kind"]
        rows.append((run, pos, kind_ok, cands[0] if cands else None))
    print(f"{'run':13} {'fault':17} {'rank':5} {'kind':5} tracer's answer")
    for run, pos, kind_ok, top in rows:
        ans = f"{top.name}: {top.kind}" if top else "-"
        print(f"{run.id:13} {run.fault:17} {pos or '-'!s:5} {'ok' if kind_ok else '':5} {ans}")
    n = len(rows) or 1
    print(f"\ntop-1 {sum(p == 1 for _, p, _, _ in rows)}/{len(rows)}, "
          f"top-3 {sum(bool(p) and p <= 3 for _, p, _, _ in rows)}/{len(rows)}, "
          f"cause and kind both right {sum(k for _, _, k, _ in rows)}/{len(rows)}"
          f" ({100 * sum(p == 1 for _, p, _, _ in rows) / n:.0f}% top-1)")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tracer")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("faults", help="list the faults tracer can inject")

    mp = sub.add_parser("map", help="print the service map of one cloud")
    mp.add_argument("--cloud", default="aws", choices=["aws", "gcp"])
    mp.add_argument("--mermaid", action="store_true", help="as a mermaid diagram")
    mp.add_argument("--kubeconfig")

    det = sub.add_parser("detect", help="what changed, and when, in a run")
    det.add_argument("run", help="run id (or a unique start of one)")
    det.add_argument("--all", action="store_true", help="include every log template")

    rk = sub.add_parser("rank", help="the most likely causes of a run's incident, with evidence")
    rk.add_argument("run")
    rk.add_argument("--top", type=int, default=3)

    iv = sub.add_parser("investigate", help="have the model check the suspects and give a verdict")
    iv.add_argument("run")
    iv.add_argument("--live", action="store_true", help="let it read the live cluster too")
    iv.add_argument("--kubeconfig")

    sc = sub.add_parser("score", help="grade tracer's top answer against the truth of every run")
    sc.add_argument("--since", help="only runs after this one (a held out set)")

    ev = sub.add_parser("eval", help="inject every fault several times and grade tracer on them")
    ev.add_argument("--repeat", type=int, default=2)
    ev.add_argument("--faults", nargs="*", default=None, help="default: all of them")
    ev.add_argument("--seed", type=int, default=7)
    ev.add_argument("--grade-only", help="grade the runs of an earlier eval (its session file)")
    ev.add_argument("--resume", help="carry on an eval that was cut off (its session file)")
    ev.add_argument("--agent", action="store_true", help="also grade the investigator")
    ev.add_argument("--agent-saved", action="store_true",
                    help="grade the investigator only where it already ran (no model calls)")
    ev.add_argument("--out", default="docs")
    ev.add_argument("--warmup", type=float, default=90)
    ev.add_argument("--hold", type=float, default=150)
    ev.add_argument("--base", default="http://localhost:8081")
    ev.add_argument("--router-log", default=os.environ.get("TRACER_ROUTER_LOG"))
    ev.add_argument("--kubeconfig")

    ex = sub.add_parser("export", help="write the runs as json for the web ui")
    ex.add_argument("--out", default="ui/public/data")
    ex.add_argument("--session", help="only the runs of this eval session file")

    inj = sub.add_parser("inject", help="break something on purpose, then put it back")
    inj.add_argument("fault", choices=sorted(faults.CATALOG))
    inj.add_argument("--cloud", default="aws", choices=["aws", "gcp"])
    inj.add_argument("--hold", type=float, default=180, help="seconds to leave it broken")
    inj.add_argument("--warmup", type=float, default=120, help="seconds of normal traffic first")
    inj.add_argument("--base", default="http://localhost:8081",
                     help="where users send requests: the router, or one cloud's ingress")
    inj.add_argument("--router-log", default=os.environ.get("TRACER_ROUTER_LOG"))
    inj.add_argument("--no-traffic", action="store_true")
    inj.add_argument("--no-collect", action="store_true")
    inj.add_argument("--kubeconfig")

    a = p.parse_args(argv)
    if a.cmd == "faults":
        for name, make in faults.CATALOG.items():
            print(f"{name:18} {make().summary}")
        return 0
    if a.cmd == "export":
        from tracer import export
        only = None
        if a.session:
            import json as _json
            only = set(_json.loads(Path(a.session).read_text())["runs"])
        n = export.export(RUNS, Path(a.out), Path("docs/eval.json"), only)
        print(f"exported {n} runs to {a.out}")
        return 0
    if a.cmd == "eval":
        return run_eval(a)
    if a.cmd == "investigate":
        return show_investigation(a)
    if a.cmd == "rank":
        return show_rank(a)
    if a.cmd == "score":
        return show_score(a)
    if a.cmd == "detect":
        return show_detection(a)
    if a.cmd == "map":
        topo = topology.build(Kube(a.kubeconfig), a.cloud)
        if a.mermaid:
            print(topo.mermaid())
            return 0
        for e in topo.edges:
            state = "" if e.allowed else "  BLOCKED by network policy"
            print(f"{e.src:30} -> {e.dst:18} :{e.port:6} {e.via}{state}")
        return 0
    return inject(a)


if __name__ == "__main__":
    sys.exit(main())
