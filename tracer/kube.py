"""Thin wrapper over kubectl and the docker nodes of the orbitops clusters.

Everything that touches a cluster goes through Kube, so tests can swap in a
fake and check exactly what a fault would have done.
"""

import json
import subprocess


class KubeError(RuntimeError):
    pass


class Kube:
    def __init__(self, kubeconfig: str | None = None, timeout: int = 60):
        self.kubeconfig = kubeconfig
        self.timeout = timeout

    def kubectl(self, cloud: str, *args: str, stdin: str | None = None) -> str:
        cmd = ["kubectl", "--context", f"orbit-{cloud}", "--request-timeout=20s"]
        if self.kubeconfig:
            cmd += ["--kubeconfig", self.kubeconfig]
        return self._run(cmd + list(args), stdin)

    def get_json(self, cloud: str, *args: str) -> dict:
        return json.loads(self.kubectl(cloud, "get", *args, "-o", "json"))

    def apply(self, cloud: str, obj: dict) -> None:
        self.kubectl(cloud, "apply", "-f", "-", stdin=json.dumps(obj))

    def node(self, cloud: str, script: str) -> str:
        """Run a shell script on the cluster's node container (k3s in docker)."""
        return self._run(["docker", "exec", f"orbit-{cloud}", "sh", "-c", script], None)

    def node_detached(self, cloud: str, script: str) -> None:
        """Start a script on the node that keeps running after this returns.
        A background job inside a plain exec dies with the exec's session."""
        self._run(["docker", "exec", "-d", f"orbit-{cloud}", "sh", "-c", script], None)

    def docker(self, *args: str) -> str:
        return self._run(["docker", *args], None)

    def _run(self, cmd: list[str], stdin: str | None) -> str:
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                           timeout=self.timeout, check=False)
        if p.returncode != 0:
            raise KubeError(f"{' '.join(cmd[:6])}...: {p.stderr.strip() or p.stdout.strip()}")
        return p.stdout
