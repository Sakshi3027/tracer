# Evaluation

20 fresh runs, every fault injected on a healthy lab, graded against what was actually broken. None of these runs were used to build or tune tracer.

| Fault | Runs | Right first | In top 3 | Kind right | Cause seen vs users | Investigator right | Investigator time |
|---|---|---|---|---|---|---|---|
| bad-config | 2 | 2/2 | 2/2 | 2/2 | - | 2/2 | 28s |
| bad-release | 2 | 2/2 | 2/2 | 2/2 | -61s | 2/2 | 56s |
| cloud-down | 2 | 2/2 | 2/2 | 2/2 | +2s | 2/2 | 50s |
| cpu-throttle | 2 | 2/2 | 2/2 | 2/2 | +18s | 2/2 | 36s |
| db-freeze | 2 | 2/2 | 2/2 | 2/2 | +12s | 2/2 | 84s |
| kafka-down | 2 | 2/2 | 2/2 | 2/2 | -50s | 2/2 | 17s |
| network-cut | 2 | 2/2 | 2/2 | 2/2 | - | 2/2 | 37s |
| oom | 2 | 2/2 | 2/2 | 2/2 | +2s | 2/2 | 70s |
| quorum-loss | 2 | 2/2 | 2/2 | 2/2 | -1s | 2/2 | 31s |
| raft-node-freeze | 2 | 2/2 | 2/2 | 2/2 | - | 2/2 | 49s |
| **all** | 20 | 20/20 | 20/20 | 20/20 | -3s | 20/20 | 40s |

"Cause seen vs users" is the median time between users first noticing and the first evidence on the real cause; negative means tracer had evidence before users felt anything. Faults users never feel have no value there.

Ranking one incident takes 36 ms (median).

## Against simple strategies

The same suspects, chosen the obvious ways: whatever went wrong first, whatever has the most anomalies, or the most recent change before users noticed.

| Fault | tracer | Earliest | Loudest | Last change |
|---|---|---|---|---|
| bad-config | 2/2 | 2/2 | 2/2 | 2/2 |
| bad-release | 2/2 | 2/2 | 2/2 | 2/2 |
| cloud-down | 2/2 | 2/2 | 2/2 | 2/2 |
| cpu-throttle | 2/2 | 1/2 | 2/2 | 1/2 |
| db-freeze | 2/2 | 0/2 | 0/2 | 0/2 |
| kafka-down | 2/2 | 1/2 | 0/2 | 2/2 |
| network-cut | 2/2 | 1/2 | 2/2 | 2/2 |
| oom | 2/2 | 2/2 | 2/2 | 2/2 |
| quorum-loss | 2/2 | 2/2 | 2/2 | 2/2 |
| raft-node-freeze | 2/2 | 2/2 | 2/2 | 2/2 |
| **all** | 20/20 | 15/20 | 16/20 | 17/20 |

## How soon it knew

Each incident replayed as if tracer were watching live, seeing only what had happened so far, ranking again every 15 seconds. The time is when its first answer became the real cause and stayed that way, counted from when users noticed (from the first anomaly for faults users never felt).

| Fault | Right and settled, per run |
|---|---|
| bad-config | +5s, +2s |
| bad-release | -60s, -60s |
| cloud-down | +12s, +19s |
| cpu-throttle | +8s, +45s |
| db-freeze | +45s, +7s |
| kafka-down | +15s, -60s |
| network-cut | +0s, +153s |
| oom | +8s, +1s |
| quorum-loss | -7s, +2s |
| raft-node-freeze | +4s, -10s |

Median, when users were hurt: +8s after they noticed. Network faults look slow here: the blocked connection is only known at the end of the window when replaying, not live.

## What this doesn't show

- These are ten kinds of fault in a lab tracer was built alongside. A fault it has no pattern for (a slow memory leak, a bad dependency upgrade, two faults at once) would test it in ways these runs don't.
- One fault at a time, on a quiet platform with steady synthetic traffic. Real incidents arrive on top of noise; the only noise here is what the platform makes by itself (like the gcp ledger's standby errors, which tracer has to ignore).
- A small sample per fault. A miss rate of one in twenty would not show up reliably.

## Every run

| Run | Fault | Truth | tracer's answer | Rank | Investigator |
|---|---|---|---|---|---|
| b3b12c1170c1 | kafka-down | kafka/down | kafka/down | 1 | kafka/bad_config |
| fd5e59c8d400 | db-freeze | postgres/frozen | postgres/frozen | 1 | postgres/frozen |
| 2082873ca3e8 | bad-config | ledger/bad_config | ledger/bad_config | 1 | ledger/bad_config |
| 4029fd97d371 | raft-node-freeze | raft-kv-0/frozen | raft-kv-0/frozen | 1 | raft-kv-0/frozen |
| 14cd51f39da2 | kafka-down | kafka/down | kafka/down | 1 | kafka/bad_config |
| c0667f66fd2f | network-cut | netpol/conveyor/network_cut | netpol/conveyor/network_cut | 1 | netpol/conveyor/network_cut |
| 57c1a8dd241e | cloud-down | cloud/down | cloud/down | 1 | cloud/down |
| 7af62551ba26 | oom | ledger-activity/oom | ledger-activity/oom | 1 | ledger-activity/oom |
| d7b0453eb27a | cpu-throttle | ledger/cpu_throttle | ledger/cpu_throttle | 1 | ledger/cpu_throttle |
| d0956358f76a | bad-release | conveyor-api/bad_release | conveyor-api/bad_release | 1 | conveyor-api/bad_release |
| 45872b90c499 | cloud-down | cloud/down | cloud/down | 1 | cloud/down |
| c398d4d0a556 | db-freeze | postgres/frozen | postgres/frozen | 1 | postgres/frozen |
| d2e43fd57ad0 | network-cut | netpol/conveyor/network_cut | netpol/conveyor/network_cut | 1 | netpol/conveyor/network_cut (fallback) |
| 91325e56df93 | raft-node-freeze | raft-kv-0/frozen | raft-kv-0/frozen | 1 | raft-kv-0/frozen |
| 182700bfc66a | oom | ledger-activity/oom | ledger-activity/oom | 1 | ledger-activity/bad_config |
| 36de63e4cd40 | quorum-loss | raft-kv/quorum_loss | raft-kv/quorum_loss | 1 | raft-kv/quorum_loss |
| 201c18715159 | bad-config | ledger/bad_config | ledger/bad_config | 1 | ledger/bad_config |
| 8851aa2283f0 | quorum-loss | raft-kv/quorum_loss | raft-kv/quorum_loss | 1 | raft-kv/quorum_loss |
| 48a1734815e3 | cpu-throttle | ledger/cpu_throttle | ledger/cpu_throttle | 1 | ledger/cpu_throttle |
| b03bd2eced0e | bad-release | conveyor-api/bad_release | conveyor-api/bad_release | 1 | conveyor-api/bad_config |
