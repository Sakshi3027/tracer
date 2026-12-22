"""A synthetic user for raft-kv, which speaks gRPC rather than HTTP.

It writes one key a second, to whichever node is leader. A follower answers
NOT_LEADER with the leader's address, and the user follows it, the same as
the raft-kv client does. Each node is reached through its own port forward,
so losing one node only hurts when the cluster can't cope without it, which
is the point: one frozen node should be invisible, two should stop writes.

The messages are a handful of strings, bytes and small numbers, so they are
encoded by hand here rather than pulling in protobuf code generation.
"""

from __future__ import annotations

import subprocess
import time
import uuid

# --- just enough protobuf ---


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def encode(fields: list[tuple[int, object]]) -> bytes:
    out = bytearray()
    for num, value in fields:
        if isinstance(value, int):
            out += _varint(num << 3) + _varint(value)
        else:
            data = value.encode() if isinstance(value, str) else value
            out += _varint(num << 3 | 2) + _varint(len(data)) + data
    return bytes(out)


def decode(buf: bytes) -> dict[int, object]:
    out: dict[int, object] = {}
    i = 0
    while i < len(buf):
        key, i = _read_varint(buf, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            out[num], i = _read_varint(buf, i)
        elif wire == 2:
            n, i = _read_varint(buf, i)
            out[num], i = buf[i:i + n], i + n
        else:
            raise ValueError(f"wire type {wire} not handled")
    return out


def _read_varint(buf: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        b = buf[i]
        i += 1
        n |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return n, i


OK, NOT_LEADER, TIMEOUT = 0, 1, 2


class PortForward:
    """kubectl port-forward to one pod, restarted when the pod restarts."""

    def __init__(self, cloud: str, namespace: str, pod: str, local: int, remote: int,
                 kubeconfig: str | None = None):
        self.cmd = ["kubectl", "--context", f"orbit-{cloud}", "-n", namespace, "port-forward",
                    f"pod/{pod}", f"{local}:{remote}"]
        if kubeconfig:
            self.cmd[1:1] = ["--kubeconfig", kubeconfig]
        self.proc: subprocess.Popen | None = None
        self.local = local

    def ensure(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            self.proc = subprocess.Popen(self.cmd, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
            time.sleep(1.5)

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


class RaftUser:
    def __init__(self, cloud: str, kubeconfig: str | None = None, nodes: int = 3,
                 base_port: int = 18301):
        import grpc  # only needed when there is raft traffic to make

        self.grpc = grpc
        self.forwards = {f"raft-kv-{i}": PortForward(cloud, "raft-kv", f"raft-kv-{i}",
                                                     base_port + i, 8000, kubeconfig)
                         for i in range(nodes)}
        for fw in self.forwards.values():
            fw.ensure()  # up front, so the first request isn't slow for our own reasons
        self.leader = "raft-kv-0"
        self.client = uuid.uuid4().hex[:8]
        self.seq = 0

    def _put(self, node: str, key: str, value: bytes, timeout: float) -> tuple[int, str]:
        fw = self.forwards[node]
        fw.ensure()
        with self.grpc.insecure_channel(f"localhost:{fw.local}") as ch:
            call = ch.unary_unary("/kv.KV/Put", request_serializer=lambda b: b,
                                  response_deserializer=lambda b: b)
            self.seq += 1
            raw = call(encode([(1, key), (2, value), (3, self.client), (4, self.seq)]),
                       timeout=timeout)
        resp = decode(raw)
        hint = resp.get(2, b"")
        return int(resp.get(1, OK)), hint.decode() if isinstance(hint, bytes) else ""

    def steps(self):
        start = time.monotonic()
        key = f"tracer/{self.client}/{int(time.time())}"
        status, tried = 0, set()
        # try the node we think leads, follow hints, then anyone left, all
        # inside one user's patience of five seconds
        candidates = [self.leader] + [n for n in self.forwards if n != self.leader]
        while candidates and time.monotonic() - start < 5:
            node = candidates.pop(0)
            if node in tried:
                continue
            tried.add(node)
            try:
                code, hint = self._put(node, key, b"x", timeout=max(5 - (time.monotonic() - start), 0.5))
            except self.grpc.RpcError:
                continue  # node not answering: try the next one
            if code == OK:
                self.leader, status = node, 200
                break
            if code == NOT_LEADER and hint:
                name = hint.split(".")[0]
                if name in self.forwards:
                    candidates.insert(0, name)
                continue
            status = 503  # TIMEOUT: it couldn't commit, which is what losing quorum looks like
        yield "raft-kv", "put", status, (time.monotonic() - start) * 1000

    def close(self):
        for fw in self.forwards.values():
            fw.close()
