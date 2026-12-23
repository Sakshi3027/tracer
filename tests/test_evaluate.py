from tracer import evaluate
from tracer.evaluate import Grade


def g(fault, rank, kind_ok, lead, hurt=True):
    return Grade("r", fault, "x/y", hurt, "x/y", rank, kind_ok, lead, 3.0)


def test_summary_counts_and_medians():
    gs = [g("db-freeze", 1, True, 20.0), g("db-freeze", 2, False, 30.0),
          g("network-cut", 1, True, None, hurt=False), g("oom", None, False, None)]
    s = evaluate.summarise(gs)
    o = s["overall"]
    assert (o["runs"], o["top1"], o["top3"], o["kind"]) == (4, 2, 3, 2)
    assert o["median_lead_s"] == 25.0
    assert s["faults"]["db-freeze"]["top1"] == 1 and s["faults"]["oom"]["top3"] == 0


def test_the_report_has_a_row_per_fault_and_every_run(tmp_path):
    gs = [g("db-freeze", 1, True, -5.0), g("oom", 1, True, 14.0)]
    p = evaluate.write(gs, evaluate.summarise(gs), tmp_path)
    text = p.read_text()
    assert "| db-freeze | 1 | 1/1 | 1/1 | 1/1 | -5s |" in text
    assert "| **all** | 2 | 2/2 |" in text
    assert (tmp_path / "eval.json").exists()


def test_shuffled_order_is_repeatable():
    seen = []
    evaluate_order = []


    import tracer.lab as lab
    ready, repair = lab.ready, lab.repair_ledger
    lab.ready = lambda log=print: True
    lab.repair_ledger = lambda log=print: None
    try:
        ids = evaluate.run_all(lambda f: seen.append(f) or f, ["a", "b", "c"], 2, seed=1,
                               log=lambda *_: None)
        evaluate_order = list(seen)
        seen.clear()
        evaluate.run_all(lambda f: seen.append(f) or f, ["a", "b", "c"], 2, seed=1, log=lambda *_: None)
    finally:
        lab.ready, lab.repair_ledger = ready, repair
    assert seen == evaluate_order and sorted(ids) == ["a", "a", "b", "b", "c", "c"]


def test_ledger_status_parsing(monkeypatch):
    import tracer.lab as lab
    out = ("aws: primary at 0/2A0001C0, standby 0 bytes behind\n"
           "gcp: standby, replayed to 0/2A0001C0, last transaction -1s ago")
    monkeypatch.setattr(lab, "_sh", lambda cmd, timeout=900: (0, out))
    assert lab.ledger_state() == {"aws": "primary", "gcp": "standby"}


def test_replay_truncates_what_tracer_could_have_seen():
    from tracer import replay
    from tracer.signals.model import Event, Series, Signals
    sig = Signals("r", 0, 300, [Event(50, "aws", "k8s", "x", "x", "A"), Event(250, "aws", "k8s", "x", "x", "B")],
                  [Series("error_ratio", "aws", "x", "x", [(0, 0.0), (100, 0.1), (200, 0.9)])])
    cut = replay.truncate(sig, 150)
    assert [e.kind for e in cut.events] == ["A"] and cut.series[0].points == [(0, 0.0), (100, 0.1)]
    assert cut.end == 150 and len(sig.events) == 2  # the original is untouched
