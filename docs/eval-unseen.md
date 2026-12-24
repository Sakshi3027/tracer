# Faults tracer was never built for

Three failure types added after the ranker was finished, with no rules written for them: a database that stalls (slow, not down), a database out of connections, and the cluster's DNS going away. Graded on whether tracer names the right component; their kinds are ones it doesn't know, so "kind right" is 0 by design.

**First pass, nothing tuned afterwards: 3 of 6.**

- **conn-exhaustion, 2 of 2.** Every service that needs postgres starts failing to get connections, and the shared dependency stands out.
- **db-stalls, 1 of 2.** A stalling database never fails a probe or logs an error; it just gets slow. When nothing on postgres itself looked wrong, tracer had no suspect to name and fell back to background noise. The fix is to infer a silent shared dependency from which entry points slowed down together.
- **dns-down, 0 of 2.** tracer doesn't watch kube-system, so it can't name coredns. A blind spot by construction, and the honest result of not watching something.


6 fresh runs, every fault injected on a healthy lab, graded against what was actually broken. None of these runs were used to build or tune tracer.

| Fault | Runs | Right first | In top 3 | Kind right | Cause seen vs users | Investigator right | Investigator time |
|---|---|---|---|---|---|---|---|
| conn-exhaustion | 2 | 2/2 | 2/2 | 0/2 | - | 2/2 | 54s |
| db-stalls | 2 | 1/2 | 1/2 | 0/2 | -46s | 0/1 | 55s |
| dns-down | 2 | 0/2 | 0/2 | 0/2 | - | 0/2 | 32s |
| **all** | 6 | 3/6 | 3/6 | 0/6 | -46s | 2/5 | 54s |

"Cause seen vs users" is the median time between users first noticing and the first evidence on the real cause; negative means tracer had evidence before users felt anything. Faults users never feel have no value there.

Ranking one incident takes 42 ms (median).

## Against simple strategies

The same suspects, chosen the obvious ways: whatever went wrong first, whatever has the most anomalies, or the most recent change before users noticed.

| Fault | tracer | Earliest | Loudest | Last change |
|---|---|---|---|---|
| conn-exhaustion | 2/2 | 1/2 | 1/2 | 1/2 |
| db-stalls | 1/2 | 1/2 | 1/2 | 1/2 |
| dns-down | 0/2 | 0/2 | 0/2 | 0/2 |
| **all** | 3/6 | 2/6 | 2/6 | 2/6 |

## How soon it knew

Each incident replayed as if tracer were watching live, seeing only what had happened so far, ranking again every 15 seconds. The time is when its first answer became the real cause and stayed that way, counted from when users noticed (from the first anomaly for faults users never felt).

| Fault | Right and settled, per run |
|---|---|
| conn-exhaustion | +121s, +135s |
| db-stalls | never, -30s |
| dns-down | never, never |

Median, when users were hurt: -30s after they noticed. Network faults look slow here: the blocked connection is only known at the end of the window when replaying, not live.

## What this doesn't show

- These are ten kinds of fault in a lab tracer was built alongside. A fault it has no pattern for (a slow memory leak, a bad dependency upgrade, two faults at once) would test it in ways these runs don't.
- One fault at a time, on a quiet platform with steady synthetic traffic. Real incidents arrive on top of noise; the only noise here is what the platform makes by itself (like the gcp ledger's standby errors, which tracer has to ignore).
- A small sample per fault. A miss rate of one in twenty would not show up reliably.

## Every run

| Run | Fault | Truth | tracer's answer | Rank | Investigator |
|---|---|---|---|---|---|
| 9466d456859c | dns-down | coredns/down | ledger/unknown | - | ledger/unknown |
| 1564c8a8c14f | db-stalls | postgres/slow | ledgerdb/unknown | - | ledgerdb/unknown (fallback) |
| cc9252ec2eb0 | conn-exhaustion | postgres/connections_exhausted | postgres/unknown | 1 | postgres/unknown (fallback) |
| ff5e79cb317c | dns-down | coredns/down | conveyor-worker/unknown | - | conveyor-worker/bad_release |
| 71030569036a | conn-exhaustion | postgres/connections_exhausted | postgres/unknown | 1 | postgres/unknown |
| 46690c883357 | db-stalls | postgres/slow | postgres/frozen | 1 | None |
