# tracer

**Finds the root cause of an outage, and gets graded on whether it found the right one.** tracer breaks the services in my [orbitops](https://github.com/Sakshi3027/orbitops) platform on purpose, records exactly what it broke, collects what an on-call engineer would see, and then has to name the cause from the evidence alone. Every answer is checked against the truth.

It starts from the part of an incident that takes the longest: everything is red, a dozen services are complaining, and somebody has to work out which one of them actually broke first. Most root-cause tools show a confident answer. tracer shows its score.

**20 out of 20 on fresh runs.** Every fault injected twice, in a shuffled order, on runs never used to build or tune it: tracer's first answer was the thing that broke, and it said what happened to it, every time. It beats every simple strategy, settles on the right answer a few seconds after users notice, and gets half of the faults it was never built for. [The full evaluation](docs/eval.md), including what it doesn't prove.

**[Live demo](https://sakshi3027.github.io/tracer/)**: every evaluation run, with what users saw, the service map, the suspects and the evidence.

![An incident: postgres frozen](docs/img/incident-db-freeze.png)

*A frozen database. Users see the job queue and the activity feed fail while ledger transfers carry on. Three services log errors; tracer names postgres, because all three need it and they broke together, and marks the rest as victims.*

| | |
|---|---|
| ![A network policy cut](docs/img/incident-network-cut.png) | ![Raft losing quorum](docs/img/incident-quorum-loss.png) |
| A deleted network policy. Nobody noticed yet: pooled connections survive a policy change. The map shows the two connections it now blocks. | Two of three raft nodes hang. Writes stop until Kubernetes restarts them; one node alone would have been invisible. |

![Scoreboard](docs/img/home.png)

## What it does

| Problem | How tracer handles it |
|---|---|
| Testing a root-cause tool honestly | Ten real failure types injected on purpose, each with its true cause recorded, and every one put back exactly as it was |
| Outages only show up when someone is using the system | Synthetic users on every service, through the same front door real users take: ledger transfers, the activity feed, job submits, raft writes over gRPC |
| Evidence is spread across five tools | One collector for Prometheus, Kubernetes events, error logs folded into patterns, what changed, and the router's view, from both clouds |
| Knowing what calls what | A service map built from the cluster's own config: ingresses, connection strings, peer lists, and which connections the network policies allow right now |
| Finding what changed, and when, without being told | Change points, dips that recover, metrics that stop reporting, new events and log patterns, all without knowing when the fault went in |
| Telling the cause from its victims | A ranker that weighs timing, the map, common causes and direct evidence, and shows its working |
| Checking the answer like an engineer would | An investigator agent with read-only tools that confirms or overrules the ranker, and falls back to it when unsure |
| Proving it keeps working | A nightly evaluation in CI on a fresh lab, failing the build if tracer gets worse |

## Results

**On 20 fresh runs** ([docs/eval.md](docs/eval.md))

| Fault | What happens | Right first | Cause seen vs users noticing |
|---|---|---|---|
| bad-release | A conveyor version fails 40% of requests and ships without canary analysis | 2/2 | 61s before |
| bad-config | A ledger deploy with a wrong database password; the rollout sticks | 2/2 | users never felt it |
| oom | The activity service gets a memory limit its JVM can't fit in, all pods at once | 2/2 | 35s after |
| cpu-throttle | The running ledger containers lose almost all their CPU, nothing in the spec changes | 2/2 | 18s after |
| db-freeze | The postgres behind conveyor stops answering but stays Running | 2/2 | 69s after |
| network-cut | Conveyor's network policy to its database is removed | 2/2 | users never felt it |
| kafka-down | Kafka goes away; the ledger's activity feed stalls | 2/2 | 5s before |
| quorum-loss | Two of three raft-kv nodes hang | 2/2 | at the same moment |
| raft-node-freeze | One raft-kv node hangs; the cluster should cope | 2/2 | users never felt it |
| cloud-down | All of AWS stops answering | 2/2 | 2s after |

"Cause seen" is when the first evidence on the real cause appeared. For db-freeze that's late: postgres's own warnings trail its victims' errors. tracer still ranks it first, because three different services that depend on it all broke together.

**Against simple strategies.** The same suspects, chosen the obvious ways ([details](docs/eval.md#against-simple-strategies)):

| Strategy | Right first, of 20 |
|---|---|
| tracer's ranker | 20 |
| The most recent change before users noticed | 17 |
| Whatever has the most anomalies | 16 |
| Whatever went wrong first | 15 |

The gap is the victims. On a frozen database all three simple strategies blamed a service that was only feeling it, every time.

**How soon it knew.** Each incident replayed as if tracer were watching live, re-ranking every 15 seconds on only what had happened so far. When users were hurt, its first answer was the real cause and stayed that way a median of **8 seconds after users noticed**, and for the bad release a minute before they did ([details](docs/eval.md#how-soon-it-knew)).

**Faults it was never built for.** Three failure types added after the ranker was finished, with no rules written for them ([details](docs/eval-unseen.md)): **3 of 6 on the first pass.** It named postgres both times the database ran out of connections. It found a stalling database once in two, because a database that is only slow logs nothing of its own. It never found the cluster's DNS going down, because it doesn't watch kube-system. Those two misses are the next things to build.

**Building it honestly**

| Check | Result |
|---|---|
| The ranker on a held out set, before any fixes | 9 of 10 right first. The miss was a real bug (metrics and the map named entry points differently), fixed and then re-tested on new runs |
| The first nightly run in CI, on a different machine | 9 of 10. A frozen raft leader made the other two nodes hold an election, and tracer read their reaction as damage. Fixed: a node counts as broken only when its own health says so |
| The investigator (gpt-oss-120b on Groq's free tier) | On all 20 runs it named the right cause: 19 verdicts of its own, one fallback to the ranker after a malformed generation. It's weaker than the ranker on what happened: the kind was right 16 of 20, and each time it disagreed with the ranker on the kind, it was wrong. On the six unseen faults it gave three verdicts of its own and agreed with the ranker every time, including when the ranker was wrong. It explains well; it hasn't yet caught a ranker mistake |
| Faults reverted cleanly | Every run puts back exactly what it changed, verified live for all ten, including when interrupted |

## How it works

1. **Break it.** `tracer inject` pauses Argo CD's self heal for the target, injects one fault (a patch, a cgroup freeze or CPU cap on the node, a deleted policy, a scale to zero, a paused cloud), holds it, and puts it back from a snapshot. Synthetic users run the whole time.
2. **Collect.** While it's still broken, the collectors pull metrics, events, logs, changes and the router's log from both clouds, plus the service map before and during. A cloud that doesn't answer is recorded as evidence.
3. **Detect.** Every series gets a change point; dips that recover and series that go silent count too. Events and config are judged against snapshots taken before the fault. Users' failures say when the incident started.
4. **Rank.** Anomalies become suspects. Each is scored on timing, whether breaking it explains what users saw (and only that), whether several of its dependents broke together, whether it is itself a victim, and direct evidence like a change, an OOM kill or a blocked connection.
5. **Investigate.** A model reads the suspects, checks them with read-only tools (timeline, map, changes, logs, live kubectl get/describe/logs) and commits to a verdict with evidence and next steps, or tracer falls back to the ranker.
6. **Grade.** `tracer eval` does all of this many times on a lab it keeps healthy itself, and scores every answer against the truth.

## Key design decisions

- **Never told when the fault went in.** Detection finds the onset from the data. A detector that peeked at the inject time would look far better than it is.
- **Scored on runs it never saw.** The evaluation only grades its own fresh runs. The 22 runs tracer was built on are kept separate, and the first held out miss is reported, not hidden.
- **Readable before clever.** The ranker is a handful of weighted signals, and every point of a score appears in the evidence it prints. The model checks the ranker; it doesn't replace it.
- **The map comes from the cluster.** Connection strings, peer lists and network policies, evaluated the way Kubernetes evaluates them. It can't drift from reality like a drawn diagram.
- **Read only, capped, recorded.** The investigator can't change anything, gets eight tool calls, and every step is saved. A wrong or missing answer falls back to the ranker and says so.

## Tech stack

Python, LangGraph, Groq (free tier, OpenAI compatible), gRPC with hand encoded protobuf, Prometheus, Kubernetes, k3s, Argo CD, Argo Rollouts, cgroups, Next.js, React, Tailwind, Playwright, GitHub Actions, GitHub Pages. The platform underneath is [orbitops](https://github.com/Sakshi3027/orbitops): Terraform, Helm, two clusters standing in for AWS and GCP.

## Repository map

| Path | What's there |
|---|---|
| `tracer/faults/` | The ten faults and the steps they're built from, each with its undo |
| `tracer/load.py`, `tracer/raftuser.py` | Synthetic users over HTTP and gRPC |
| `tracer/signals/` | Collectors: metrics, events, logs, changes, router |
| `tracer/topology.py` | The service map and network policy evaluation |
| `tracer/detect.py` | Change points, dips, silences, novelty |
| `tracer/rank.py` | Suspects, scores and evidence |
| `tracer/agent/` | The investigator: tools, model, the LangGraph loop |
| `tracer/evaluate.py`, `tracer/lab.py` | The evaluation, and keeping the lab healthy between runs |
| `tracer/baselines.py`, `tracer/replay.py` | Simple strategies to beat, and replaying an incident as if watching live |
| `ui/` | The static web ui, with the evaluation runs to show |
| `docs/` | The evaluation report and screenshots |

## Run it locally

Needs the [orbitops](https://github.com/Sakshi3027/orbitops) lab running (two k3s clusters in Docker, about 8 GB of RAM), Python 3.11+, and Node 22 for the ui.

```bash
pip install -e ".[dev,raft,agent]"
export TRACER_ORBITOPS=~/orbitops KUBECONFIG=~/orbitops/kubeconfig
set -a; . ~/orbitops/.cache/local-secrets.env; set +a

tracer faults                      # what it can break
tracer map                         # the service map, from the cluster itself
tracer inject db-freeze            # break it, collect, put it back
tracer detect <run>                # what changed, and when
tracer rank <run>                  # the suspects, with evidence
GROQ_API_KEY=... tracer investigate <run> --live
tracer eval --repeat 2             # the whole evaluation

tracer export && cd ui && npm ci && npx next build   # the ui, in ui/out
```

## Tests

```bash
pytest -q        # 76 tests: faults and their undo, collectors, the map and network policy
                 # rules, detection, ranking, the investigator with a scripted model
```

CI runs them on every push. The nightly `eval` workflow builds the whole orbitops lab on a GitHub runner, runs every fault, and fails if any run's cause falls out of the top three.

## Notes from building it

- **Kubernetes heals faster than you'd think.** A frozen pod gets restarted by its liveness probe within about a minute and a half. Raft quorum loss turned into a dip that recovers, so detection had to learn dips as well as steps.
- **Network policies only stop new connections.** Deleting one left conveyor working on its pooled connections. The outage was real but delayed, so tracer finds it from the blocked edges in the map rather than from users.
- **A bad image tag can't cause an outage here.** The orbitops admission policy refuses any image CI didn't sign, so that fault never got past the front door and was replaced with quorum loss.
- **Kubernetes reuses event objects.** A warning that fired in an earlier incident carries that incident's first-seen time. Events had to be judged against a snapshot, like config, or old ones looked new and new ones looked old.
- **kubectl hides managedFields.** Change times kept coming out wrong until the collector asked for them explicitly.
- **Packet loss doesn't hurt on a LAN.** Dropping most of the packets to the database changed nothing users could feel: between pods on one machine, Linux recovers a lost packet in milliseconds. The slow-database fault became a database that stalls instead.
- **One of my own bugs hid in the timing numbers.** Grouping the front door metrics by host reused a variable name and overwrote each metric's name with the host. The answers stayed right, but "when users noticed" fired during warm up. Replaying incidents is what exposed it.
- **The platform has its own noise.** The GCP ledger's outbox relay keeps writing to its read only standby database. tracer has to ignore it, and orbitops has a bug to fix.

## Known limitations

- **Faults it wasn't built for.** Half right on the first try. A dependency that is only slow, and anything in kube-system, are blind spots today.
- **One fault at a time.** Two at once would test it in ways these runs don't.
- **A quiet lab.** Steady synthetic traffic on a platform with little else going on. Real incidents sit on top of much more noise.
- **The investigator follows the ranker.** It reads the same evidence and has never overruled the ranker's cause, even when the ranker was wrong on an unseen fault. It adds the explanation and next steps, not a second opinion yet. Giving it evidence the ranker doesn't use (live kubectl, which it has but rarely needs on recorded runs) is the way to change that.
- **Local clusters.** Everything runs on two k3s clusters on one machine, standing in for EKS and GKE.

## License

MIT
