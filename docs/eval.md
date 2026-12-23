# Evaluation

20 fresh runs, every fault injected on a healthy lab, graded against what was actually broken. None of these runs were used to build or tune tracer.

| Fault | Runs | Right first | In top 3 | Kind right | Cause seen vs users |
|---|---|---|---|---|---|
| bad-config | 2 | 2/2 | 2/2 | 2/2 | - |
| bad-release | 2 | 2/2 | 2/2 | 2/2 | -61s |
| cloud-down | 2 | 2/2 | 2/2 | 2/2 | +2s |
| cpu-throttle | 2 | 2/2 | 2/2 | 2/2 | +18s |
| db-freeze | 2 | 2/2 | 2/2 | 2/2 | +69s |
| kafka-down | 2 | 2/2 | 2/2 | 2/2 | -5s |
| network-cut | 2 | 2/2 | 2/2 | 2/2 | - |
| oom | 2 | 2/2 | 2/2 | 2/2 | +35s |
| quorum-loss | 2 | 2/2 | 2/2 | 2/2 | -1s |
| raft-node-freeze | 2 | 2/2 | 2/2 | 2/2 | - |
| **all** | 20 | 20/20 | 20/20 | 20/20 | +2s |

"Cause seen vs users" is the median time between users first noticing and the first evidence on the real cause; negative means tracer had evidence before users felt anything. Faults users never feel have no value there.

Ranking one incident takes 39 ms (median).

## What this doesn't show

- These are ten kinds of fault in a lab tracer was built alongside. A fault it has no pattern for (a slow memory leak, a bad dependency upgrade, two faults at once) would test it in ways these runs don't.
- One fault at a time, on a quiet platform with steady synthetic traffic. Real incidents arrive on top of noise; the only noise here is what the platform makes by itself (like the gcp ledger's standby errors, which tracer has to ignore).
- A small sample per fault. A miss rate of one in twenty would not show up reliably.

## Every run

| Run | Fault | Truth | tracer's answer | Rank |
|---|---|---|---|---|
| b3b12c1170c1 | kafka-down | kafka/down | kafka/down | 1 |
| fd5e59c8d400 | db-freeze | postgres/frozen | postgres/frozen | 1 |
| 2082873ca3e8 | bad-config | ledger/bad_config | ledger/bad_config | 1 |
| 4029fd97d371 | raft-node-freeze | raft-kv-0/frozen | raft-kv-0/frozen | 1 |
| 14cd51f39da2 | kafka-down | kafka/down | kafka/down | 1 |
| c0667f66fd2f | network-cut | netpol/conveyor/network_cut | netpol/conveyor/network_cut | 1 |
| 57c1a8dd241e | cloud-down | cloud/down | cloud/down | 1 |
| 7af62551ba26 | oom | ledger-activity/oom | ledger-activity/oom | 1 |
| d7b0453eb27a | cpu-throttle | ledger/cpu_throttle | ledger/cpu_throttle | 1 |
| d0956358f76a | bad-release | conveyor-api/bad_release | conveyor-api/bad_release | 1 |
| 45872b90c499 | cloud-down | cloud/down | cloud/down | 1 |
| c398d4d0a556 | db-freeze | postgres/frozen | postgres/frozen | 1 |
| d2e43fd57ad0 | network-cut | netpol/conveyor/network_cut | netpol/conveyor/network_cut | 1 |
| 91325e56df93 | raft-node-freeze | raft-kv-0/frozen | raft-kv-0/frozen | 1 |
| 182700bfc66a | oom | ledger-activity/oom | ledger-activity/oom | 1 |
| 36de63e4cd40 | quorum-loss | raft-kv/quorum_loss | raft-kv/quorum_loss | 1 |
| 201c18715159 | bad-config | ledger/bad_config | ledger/bad_config | 1 |
| 8851aa2283f0 | quorum-loss | raft-kv/quorum_loss | raft-kv/quorum_loss | 1 |
| 48a1734815e3 | cpu-throttle | ledger/cpu_throttle | ledger/cpu_throttle | 1 |
| b03bd2eced0e | bad-release | conveyor-api/bad_release | conveyor-api/bad_release | 1 |
