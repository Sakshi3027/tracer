"""The pieces every fault is built from.

A fault is a list of steps. Each step knows how to break one thing and how
to put it back exactly as it was. Injecting runs the steps in order; if one
fails, the ones already done are undone, so a half injected fault never
stays behind. Reverting undoes every step in reverse.

Argo CD would heal most of these within a minute, which is what it should do
in production but ruins an experiment, so faults on Argo managed objects
first turn off self heal for that app (and the root app, which would
otherwise turn it back on).
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field

from tracer.kube import Kube


@dataclass(frozen=True)
class Truth:
    """What actually broke. This is what tracer gets graded against."""

    service: str  # the user facing app that suffers: ledger, conveyor, raft-kv
    component: str  # the thing that broke: conveyor-api, postgres, cloud/aws
    kind: str  # what happened to it: bad_release, oom, frozen, ...

    def as_dict(self) -> dict:
        return {"service": self.service, "component": self.component, "kind": self.kind}


class Step:
    def do(self, kube: Kube, cloud: str) -> None:
        raise NotImplementedError

    def undo(self, kube: Kube, cloud: str) -> None:
        raise NotImplementedError

    def describe(self) -> str:
        raise NotImplementedError


# metadata a cluster writes itself; it has to go before an object can be put back
_SERVER_FIELDS = ("resourceVersion", "uid", "creationTimestamp", "generation", "managedFields")


def restorable(obj: dict) -> dict:
    obj = copy.deepcopy(obj)
    obj.pop("status", None)
    meta = obj.get("metadata", {})
    for f in _SERVER_FIELDS:
        meta.pop(f, None)
    meta.get("annotations", {}).pop("kubectl.kubernetes.io/last-applied-configuration", None)
    return obj


@dataclass
class PauseSelfHeal(Step):
    """Stop Argo from fixing the fault before anyone notices it."""

    app: str
    root: str = "root"

    def do(self, kube, cloud):
        for name in (self.root, self.app):
            self._set(kube, cloud, name, False)

    def undo(self, kube, cloud):
        for name in (self.app, self.root):
            self._set(kube, cloud, name, True)

    def _set(self, kube, cloud, name, on):
        patch = {"spec": {"syncPolicy": {"automated": {"selfHeal": on}}}}
        kube.kubectl(cloud, "-n", "argocd", "patch", "application", name,
                     "--type", "merge", "-p", json.dumps(patch))

    def describe(self):
        return f"pause argo self heal for {self.app}"


@dataclass
class Patch(Step):
    """JSON patch a live object, keeping a copy of it to put back afterwards."""

    namespace: str
    ref: str  # kind/name, e.g. deployment/ledger
    ops: list[dict]
    _saved: dict | None = field(default=None, repr=False)

    def do(self, kube, cloud):
        self._saved = kube.get_json(cloud, "-n", self.namespace, self.ref)
        kube.kubectl(cloud, "-n", self.namespace, "patch", self.ref,
                     "--type", "json", "-p", json.dumps(self.ops))

    def undo(self, kube, cloud):
        # replace, not apply: apply merges, and would keep a field we added
        kube.kubectl(cloud, "-n", self.namespace, "replace", "-f", "-",
                     stdin=json.dumps(restorable(self._saved)))

    def describe(self):
        return f"patch {self.namespace}/{self.ref}"


@dataclass
class ScaleZero(Step):
    namespace: str
    ref: str
    _replicas: int = 1

    def do(self, kube, cloud):
        obj = kube.get_json(cloud, "-n", self.namespace, self.ref)
        self._replicas = obj["spec"].get("replicas", 1)
        kube.kubectl(cloud, "-n", self.namespace, "scale", self.ref, "--replicas=0")

    def undo(self, kube, cloud):
        kube.kubectl(cloud, "-n", self.namespace, "scale", self.ref,
                     f"--replicas={self._replicas}")

    def describe(self):
        return f"scale {self.namespace}/{self.ref} to zero"


@dataclass
class Delete(Step):
    """Delete an object that isn't managed by Argo (terraform owns network policies)."""

    namespace: str
    ref: str
    _saved: dict | None = field(default=None, repr=False)

    def do(self, kube, cloud):
        self._saved = kube.get_json(cloud, "-n", self.namespace, self.ref)
        kube.kubectl(cloud, "-n", self.namespace, "delete", self.ref, "--wait=false")

    def undo(self, kube, cloud):
        kube.kubectl(cloud, "-n", self.namespace, "create", "-f", "-",
                     stdin=json.dumps(restorable(self._saved)))

    def describe(self):
        return f"delete {self.namespace}/{self.ref}"


@dataclass
class Freeze(Step):
    """Freeze every process in one container through its cgroup.

    Like a process stuck on a dead disk or a long GC pause: the pod still
    looks Running, connections open but nothing answers. SIGSTOP from inside
    the container can't do this, because the kernel ignores it for PID 1.
    """

    namespace: str
    pod: str
    container: str

    def _script(self, freeze: bool) -> str:
        find = (
            "set -e; "
            f"id=$(crictl ps -q --name '^{self.container}$' "
            f"--label io.kubernetes.pod.namespace={self.namespace} "
            f"--label io.kubernetes.pod.name={self.pod} | head -1); "
            '[ -n "$id" ] || { echo "container not found" >&2; exit 1; }; '
            "pid=$(crictl inspect -o go-template --template '{{.info.pid}}' $id); "
        )
        v1 = "FROZEN" if freeze else "THAWED"
        v2 = 1 if freeze else 0
        return find + (
            # cgroup v1: the freezer controller. /proc/<pid>/cgroup gives the path
            # from the host's root, and the node is itself a docker container,
            # so drop the /docker/<id> part to get the path the node sees
            "if [ -d /sys/fs/cgroup/freezer ]; then "
            "  cg=$(sed -n 's/^[0-9]*:freezer://p' /proc/$pid/cgroup | sed 's|^/docker/[0-9a-f]*||'); "
            f"  echo {v1} > /sys/fs/cgroup/freezer$cg/freezer.state; "
            # cgroup v2: find the group that holds the pid and use cgroup.freeze
            "else "
            "  for f in $(find /sys/fs/cgroup -name cgroup.procs); do "
            '    if grep -qx "$pid" "$f"; then cg=$(dirname "$f"); break; fi; '
            "  done; "
            '  [ -n "$cg" ] || { echo "no cgroup for $pid" >&2; exit 1; }; '
            f'  echo {v2} > "$cg/cgroup.freeze"; '
            "fi"
        )

    def do(self, kube, cloud):
        kube.node(cloud, self._script(True))

    def undo(self, kube, cloud):
        kube.node(cloud, self._script(False))

    def describe(self):
        return f"freeze {self.namespace}/{self.pod}/{self.container}"


@dataclass
class Throttle(Step):
    """Cap the cpu of every running container of one app, straight in its
    cgroup on the node. Nothing in the pod spec changes, the same as a noisy
    neighbour or a node that is out of cpu: kubectl describe looks fine."""

    namespace: str
    container: str
    millicores: int
    _saved: list[str] = field(default_factory=list, repr=False)

    def do(self, kube, cloud):
        quota = self.millicores * 100  # per 100ms period
        out = kube.node(cloud, (
            "set -e; "
            f"for id in $(crictl ps -q --name '^{self.container}$' "
            f"--label io.kubernetes.pod.namespace={self.namespace}); do "
            "  pid=$(crictl inspect -o go-template --template '{{.info.pid}}' $id); "
            "  if [ -d /sys/fs/cgroup/cpu ]; then "
            "    cg=/sys/fs/cgroup/cpu$(sed -n 's/^[0-9]*:cpu,cpuacct://p;s/^[0-9]*:cpu://p' "
            "/proc/$pid/cgroup | head -1 | sed 's|^/docker/[0-9a-f]*||'); "
            '    echo "v1 $cg $(cat $cg/cpu.cfs_quota_us)"; '
            f"    echo {quota} > $cg/cpu.cfs_quota_us; "
            "  else "
            "    for f in $(find /sys/fs/cgroup -name cgroup.procs); do "
            '      if grep -qx "$pid" "$f"; then cg=$(dirname "$f"); break; fi; '
            "    done; "
            '    echo "v2 $cg $(cut -d" " -f1 $cg/cpu.max)"; '
            f'    echo "{quota} 100000" > $cg/cpu.max; '
            "  fi; "
            "done"
        ))
        self._saved = [line for line in out.splitlines() if line.startswith("v")]
        if not self._saved:
            raise RuntimeError(f"no running {self.container} containers in {self.namespace}")

    def undo(self, kube, cloud):
        script = []
        for line in self._saved:
            version, cg, old = line.split()
            if version == "v1":
                script.append(f"echo {old} > {cg}/cpu.cfs_quota_us")
            else:
                script.append(f'echo "{old} 100000" > {cg}/cpu.max')
        # a container restarted since is already unthrottled, and its old
        # cgroup is gone; that's fine
        kube.node(cloud, "; ".join(f"{c} 2>/dev/null || true" for c in script))

    def describe(self):
        return f"throttle {self.namespace}/{self.container} to {self.millicores}m"


def _pid_of(namespace: str, pod: str, container: str) -> str:
    return (f"id=$(crictl ps -q --name '^{container}$' "
            f"--label io.kubernetes.pod.namespace={namespace} "
            f"--label io.kubernetes.pod.name={pod} | head -1); "
            '[ -n "$id" ] || { echo "container not found" >&2; exit 1; }; '
            "pid=$(crictl inspect -o go-template --template '{{.info.pid}}' $id); ")


@dataclass
class Stall(Step):
    """Pause one container again and again: frozen for `frozen_ms`, running
    for `running_ms`, over and over. It stays up and keeps answering, just
    slowly, like a database on a sick disk or one stuck in long gc pauses.
    A loop on the node does the toggling; undo stops it and thaws."""

    namespace: str
    pod: str
    container: str
    frozen_ms: int = 300
    running_ms: int = 200

    def _cg(self) -> str:
        # the container's freezer, v1 or v2, as Freeze finds it
        return (_pid_of(self.namespace, self.pod, self.container)
                + "if [ -d /sys/fs/cgroup/freezer ]; then "
                "f=/sys/fs/cgroup/freezer$(sed -n 's/^[0-9]*:freezer://p' /proc/$pid/cgroup "
                "| sed 's|^/docker/[0-9a-f]*||')/freezer.state; on=FROZEN; off=THAWED; "
                "else for c in $(find /sys/fs/cgroup -name cgroup.procs); do "
                'if grep -qx "$pid" "$c"; then f=$(dirname "$c")/cgroup.freeze; break; fi; done; '
                "on=1; off=0; fi; ")

    @property
    def _pidfile(self) -> str:
        return f"/tmp/tracer-stall-{self.namespace}-{self.pod}"

    def do(self, kube, cloud):
        on, off = self.frozen_ms / 1000, self.running_ms / 1000
        kube.node(cloud, "set -e; " + self._cg() + 'test -n "$f"')  # fail now, not silently later
        kube.node_detached(cloud, self._cg() + (
            f"echo $$ > {self._pidfile}; "
            f"while true; do echo $on > $f; sleep {on}; echo $off > $f; sleep {off}; done"))
        kube.node(cloud, f"for i in 1 2 3 4 5 6 7 8 9 10; do [ -s {self._pidfile} ] && exit 0; "
                         "sleep 0.3; done; echo 'stall loop did not start' >&2; exit 1")

    def undo(self, kube, cloud):
        kube.node(cloud, f"kill $(cat {self._pidfile}) 2>/dev/null || true; rm -f {self._pidfile}; "
                  + self._cg() + "echo $off > $f")

    def describe(self):
        return f"stall {self.namespace}/{self.pod} {self.frozen_ms}ms of every {self.frozen_ms + self.running_ms}ms"


@dataclass
class Exec(Step):
    """Run a command inside a container, and another to undo it."""

    namespace: str
    pod: str
    container: str
    command: str
    undo_command: str
    label: str = ""

    def do(self, kube, cloud):
        kube.kubectl(cloud, "-n", self.namespace, "exec", self.pod, "-c", self.container,
                     "--", "sh", "-c", self.command)

    def undo(self, kube, cloud):
        kube.kubectl(cloud, "-n", self.namespace, "exec", self.pod, "-c", self.container,
                     "--", "sh", "-c", self.undo_command)

    def describe(self):
        return self.label or f"exec in {self.namespace}/{self.pod}"


@dataclass
class PauseCloud(Step):
    """The whole cloud stops answering, same as the orbitops failover tests."""

    def do(self, kube, cloud):
        kube.docker("pause", f"orbit-{cloud}")

    def undo(self, kube, cloud):
        kube.docker("unpause", f"orbit-{cloud}")

    def describe(self):
        return "pause the whole cloud"


@dataclass
class Fault:
    name: str
    summary: str
    truth: Truth
    steps: list[Step]

    def inject(self, kube: Kube, cloud: str) -> None:
        done: list[Step] = []
        try:
            for step in self.steps:
                step.do(kube, cloud)
                done.append(step)
        except Exception:
            for step in reversed(done):
                step.undo(kube, cloud)
            raise
        self._done = done

    def revert(self, kube: Kube, cloud: str) -> list[str]:
        """Undo every step, carrying on past failures so one bad undo can't
        leave the rest broken. Returns the undo errors, if any."""
        errors = []
        for step in reversed(getattr(self, "_done", self.steps)):
            try:
                step.undo(kube, cloud)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{step.describe()}: {e}")
        return errors
