import argparse
import sys

from tracer import faults, runs
from tracer.kube import Kube


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tracer")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("faults", help="list the faults tracer can inject")

    inj = sub.add_parser("inject", help="break something on purpose, then put it back")
    inj.add_argument("fault", choices=sorted(faults.CATALOG))
    inj.add_argument("--cloud", default="aws", choices=["aws", "gcp"])
    inj.add_argument("--hold", type=float, default=180, help="seconds to leave it broken")
    inj.add_argument("--kubeconfig")

    a = p.parse_args(argv)
    if a.cmd == "faults":
        for name, make in faults.CATALOG.items():
            f = make()
            print(f"{name:18} {f.summary}")
        return 0

    fault = faults.get(a.fault)
    print(f"injecting {fault.name} on {a.cloud}: {fault.summary}")
    run = runs.execute(fault, Kube(a.kubeconfig), a.cloud, a.hold)
    for e in run.revert_errors:
        print(f"could not undo: {e}", file=sys.stderr)
    print(f"run {run.id} done, broken for {run.reverted_at - run.injected_at:.0f}s")
    return 1 if run.revert_errors else 0


if __name__ == "__main__":
    sys.exit(main())
