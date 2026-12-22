import json

import pytest

from tests.fake import FakeKube
from tracer import faults, runs
from tracer.faults.base import restorable


def test_catalog_has_ten_faults_with_truth():
    assert len(faults.CATALOG) == 10
    for name, make in faults.CATALOG.items():
        f = make()
        assert f.name == name
        assert f.truth.service and f.truth.component and f.truth.kind
        assert f.steps


def test_each_run_gets_fresh_steps():
    a, b = faults.get("bad-release"), faults.get("bad-release")
    assert a.steps[1] is not b.steps[1]


def test_unknown_fault_names_the_real_ones():
    with pytest.raises(KeyError, match="bad-release"):
        faults.get("nope")


def test_argo_paused_before_patch_and_resumed_after_restore():
    live = {"apiVersion": "argoproj.io/v1alpha1", "kind": "Rollout",
            "metadata": {"name": "conveyor-api", "resourceVersion": "9", "uid": "u"},
            "spec": {"replicas": 1}, "status": {"phase": "Healthy"}}
    kube = FakeKube({"rollout/conveyor-api": live})
    f = faults.get("bad-release")
    f.inject(kube, "aws")
    f.revert(kube, "aws")
    seq = [c for c in kube.calls if c[0] == "kubectl"]
    joined = [" ".join(map(str, c[:8])) for c in seq]
    pause = [i for i, c in enumerate(joined) if '"selfHeal": false' in " ".join(map(str, seq[i]))]
    resume = [i for i, c in enumerate(joined) if '"selfHeal": true' in " ".join(map(str, seq[i]))]
    patch = next(i for i, c in enumerate(seq) if "patch" in c and "rollout/conveyor-api" in c)
    replace = next(i for i, c in enumerate(seq) if "replace" in c)
    assert max(pause) < patch < replace < min(resume)
    # the root app is paused first and resumed last, or it would turn the app's self heal back on
    assert "root" in seq[pause[0]] and "root" in seq[resume[-1]]


def test_restore_puts_back_the_snapshot_without_server_fields():
    live = {"kind": "Deployment", "metadata": {"name": "ledger", "resourceVersion": "5",
            "managedFields": [], "annotations": {"kubectl.kubernetes.io/last-applied-configuration": "{}",
                                                 "keep": "me"}},
            "spec": {"template": {"spec": {"containers": [{"name": "ledger", "env": []}]}}},
            "status": {"ready": 2}}
    kube = FakeKube({"deployment/ledger": live})
    f = faults.get("bad-config")
    f.inject(kube, "gcp")
    f.revert(kube, "gcp")
    replace = next(c for c in kube.calls if "replace" in c)
    put_back = json.loads(dict([replace[-1]])["stdin"])
    assert put_back == restorable(live)
    assert "status" not in put_back and "resourceVersion" not in put_back["metadata"]
    assert put_back["metadata"]["annotations"] == {"keep": "me"}
    assert all(c[1] == "gcp" for c in kube.calls)


def test_failed_inject_undoes_what_it_already_did():
    kube = FakeKube(fail_on="--type json")
    f = faults.get("oom")
    with pytest.raises(RuntimeError):
        f.inject(kube, "aws")
    flat = [" ".join(map(str, c)) for c in kube.calls]
    assert any('"selfHeal": false' in c for c in flat)
    assert any('"selfHeal": true' in c for c in flat), "argo self heal left off after a failed inject"


def test_revert_keeps_going_past_a_failed_step():
    kube = FakeKube({"deployment/ledger": {"kind": "Deployment", "metadata": {}, "spec": {}}})
    f = faults.get("cpu-throttle")
    f.inject(kube, "aws")
    kube.fail_on = "replace"
    errors = f.revert(kube, "aws")
    assert len(errors) == 1 and "patch ledger/deployment/ledger" in errors[0]
    assert any('"selfHeal": true' in " ".join(map(str, c)) for c in kube.calls)


def test_freeze_targets_one_container_by_cgroup():
    kube = FakeKube()
    f = faults.get("db-freeze")
    f.inject(kube, "aws")
    f.revert(kube, "aws")
    scripts = [c[2] for c in kube.calls if c[0] == "node"]
    assert len(scripts) == 2
    assert "io.kubernetes.pod.name=postgres-0" in scripts[0]
    assert "io.kubernetes.pod.namespace=data" in scripts[0]
    assert scripts[0].endswith("cgroup.freeze") and "echo 1 >" in scripts[0]
    assert "echo 0 >" in scripts[1]


def test_scale_zero_puts_back_the_old_count():
    kube = FakeKube({"statefulset/kafka": {"spec": {"replicas": 3}}})
    f = faults.get("kafka-down")
    f.inject(kube, "aws")
    f.revert(kube, "aws")
    scales = [c for c in kube.calls if "scale" in c]
    assert "--replicas=0" in scales[0] and "--replicas=3" in scales[1]


def test_cloud_down_pauses_and_unpauses_the_node():
    kube = FakeKube()
    f = faults.get("cloud-down")
    f.inject(kube, "gcp")
    f.revert(kube, "gcp")
    assert kube.calls == [("docker", "pause", "orbit-gcp"), ("docker", "unpause", "orbit-gcp")]


def test_run_is_recorded_and_reverted_even_when_interrupted(tmp_path):
    log = tmp_path / "runs.jsonl"
    kube = FakeKube()

    def ctrl_c(_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        runs.execute(faults.get("cloud-down"), kube, "aws", hold=60, log=log, sleep=ctrl_c)
    assert kube.calls[-1] == ("docker", "unpause", "orbit-aws")
    [run] = runs.load(log)
    assert run.fault == "cloud-down" and run.truth == {"service": "all", "component": "cloud", "kind": "down"}


def test_run_timestamps(tmp_path):
    t = iter([100.0, 280.0])
    run = runs.execute(faults.get("network-cut"), FakeKube(), "aws", hold=180,
                       log=tmp_path / "r.jsonl", sleep=lambda s: None, clock=lambda: next(t))
    assert (run.injected_at, run.reverted_at) == (100.0, 280.0)
