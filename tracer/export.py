"""Write what the web ui shows, as static json: one file per run plus an
index and the evaluation. The ui is a static site, so it can be opened from
a folder or hosted anywhere, with no server reading the cluster."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from tracer import detect, rank, runs
from tracer.load import load_results


def run_json(run: runs.Run, run_dir: Path) -> dict:
    d, cands = rank.rank_run(run_dir, run.cloud)
    t0 = d.onset or (d.anomalies[0].t if d.anomalies else run.injected_at)
    users = {}
    for (service, op, name), points in detect.user_series(
            load_results(run_dir / "traffic.jsonl")).items():
        users.setdefault(f"{service} {op}", {})[name] = [[round(t - t0), round(v, 3)]
                                                          for t, v in points]
    # the first two log templates per component are plenty for a timeline
    seen: dict[str, int] = {}
    anomalies = []
    for a in d.anomalies:
        if a.source == "log":
            seen[a.component] = seen.get(a.component, 0) + 1
            if seen[a.component] > 2:
                continue
        anomalies.append({**asdict(a), "t": round(a.t - t0)})
    topos = {}
    for cloud in ("aws", "gcp"):
        before = rank.load_topology(run_dir, cloud)
        now_p = run_dir / f"topology-{cloud}.json"
        now = json.loads(now_p.read_text()) if now_p.exists() else None
        if before:
            topos[cloud] = {"before": before.to_dict(), "now": now}
    inv_p = run_dir / "investigation.json"
    return {
        "id": run.id, "fault": run.fault, "cloud": run.cloud, "truth": run.truth,
        "injected": round(run.injected_at - t0), "reverted": round(run.reverted_at - t0),
        "users_hurt": d.onset is not None, "users": users, "anomalies": anomalies,
        "suspects": [{"name": c.name, "cloud": c.cloud, "kind": c.kind, "score": c.score,
                      "onset": round(c.onset - t0), "instances": c.instances,
                      "evidence": c.evidence, "right": rank.matches(c, run.truth, run.cloud)}
                     for c in cands[:5]],
        "topology": topos,
        "investigation": json.loads(inv_p.read_text()) if inv_p.exists() else None,
    }


def export(runs_dir: Path, out: Path, eval_json: Path | None = None,
           only: set[str] | None = None) -> int:
    (out / "runs").mkdir(parents=True, exist_ok=True)
    for old in (out / "runs").glob("*.json"):
        old.unlink()
    index = []
    for run in runs.load(runs_dir / "runs.jsonl"):
        if only is not None and run.id not in only:
            continue
        run_dir = runs_dir / run.id
        if not (run_dir / "topology-before-aws.json").exists():
            continue  # from before tracer kept maps
        r = run_json(run, run_dir)
        (out / "runs" / f"{run.id}.json").write_text(json.dumps(r))
        top = r["suspects"][0] if r["suspects"] else None
        index.append({"id": run.id, "fault": run.fault, "truth": run.truth,
                      "answer": f"{top['name']}: {top['kind']}" if top else "-",
                      "right": bool(top and top["right"]), "users_hurt": r["users_hurt"],
                      "when": run.injected_at})
    index.sort(key=lambda x: -x["when"])
    (out / "index.json").write_text(json.dumps(index))
    if eval_json and eval_json.exists():
        (out / "eval.json").write_text(eval_json.read_text())
    return len(index)
