import json


class FakeKube:
    """Records every command instead of running it. get returns a canned
    object so steps that snapshot something have something to snapshot."""

    def __init__(self, objects=None, fail_on=None):
        self.calls = []
        self.objects = objects or {}
        self.fail_on = fail_on

    def _record(self, call):
        self.calls.append(call)
        if self.fail_on and self.fail_on in " ".join(map(str, call)):
            raise RuntimeError(f"boom: {self.fail_on}")

    def kubectl(self, cloud, *args, stdin=None):
        self._record(("kubectl", cloud, *args) + ((("stdin", stdin),) if stdin else ()))
        return ""

    def get_json(self, cloud, *args):
        self._record(("get", cloud, *args))
        ref = args[-1]
        return json.loads(json.dumps(self.objects.get(ref, {"kind": "X", "metadata": {}, "spec": {}})))

    def node(self, cloud, script):
        self._record(("node", cloud, script))
        return ""

    def node_detached(self, cloud, script):
        self._record(("node-detached", cloud, script))

    def docker(self, *args):
        self._record(("docker", *args))
        return ""
