from tracer import detect
from tracer.load import Result
from tracer.signals.model import Event, Series, Signals
from tracer.topology import Edge, Node, Topology


def pts(values, start=0, step=15):
    return [(start + i * step, v) for i, v in enumerate(values)]


def test_change_point_finds_the_step():
    k, before, after, _ = detect.change_point([0, 0.01, 0, 0.02, 0, 0.9, 0.95, 0.9, 1.0])
    assert k == 5 and before < 0.05 and after > 0.9


def test_a_step_up_in_errors_is_an_anomaly_with_its_onset():
    values = [0.0, 0.01, 0.0, 0.01, 0.0, 0.0, 0.5, 0.6, 0.55, 0.6]
    t, detail, score = detect.series_anomaly("error_ratio", pts(values), end=150)
    assert t == 90 and "rose" in detail and score >= detect.Z


def test_shifts_the_wrong_way_or_too_small_are_ignored():
    assert detect.series_anomaly("error_ratio", pts([0.5] * 6 + [0.0] * 4), end=150) is None
    assert detect.series_anomaly("error_ratio", pts([0.0] * 6 + [0.01] * 4), end=150) is None
    # noisy latency that wobbles around the same level
    assert detect.series_anomaly("p95_seconds", pts([0.1, 0.3, 0.1, 0.3, 0.1, 0.3, 0.1, 0.3]),
                                 end=120) is None


def test_a_series_that_stops_reporting_is_an_anomaly():
    t, detail, _ = detect.series_anomaly("raft_commits", pts([5, 5, 6, 5, 5, 6]), end=300)
    assert t == 75 and "stopped reporting" in detail


def test_not_enough_points_is_not_an_anomaly():
    assert detect.series_anomaly("error_ratio", pts([0, 1, 1]), end=45) is None


def sig(events=(), series=()):
    return Signals("r", 0, 300, list(events), list(series))


def test_new_warnings_count_old_ones_dont():
    old = [Event(t, "aws", "k8s", "ledger", "ledger", "Unhealthy", "probe", 1) for t in (10, 200)]
    new = [Event(250, "aws", "k8s", "data", "postgres-0", "Unhealthy", "probe", 3)]
    out = detect.from_events(sig(old + new))
    assert [(a.component, a.t) for a in out] == [("postgres-0", 250)]
    assert "(x3)" in out[0].detail


def test_a_warning_that_got_much_more_frequent_counts():
    evs = [Event(10, "aws", "k8s", "ledger", "ledger", "BackOff", "x", 1),
           Event(250, "aws", "k8s", "ledger", "ledger", "BackOff", "x", 40)]
    [a] = detect.from_events(sig(evs))
    assert a.score > 5


def test_changes_are_always_kept():
    evs = [Event(5, "aws", "change", "ledger", "ledger", "config-changed", "env A: 1 -> 2")]
    [a] = detect.from_events(sig(evs))
    assert a.source == "change" and a.score == 0


def test_log_templates_group_lines_that_differ_only_in_numbers():
    evs = [Event(200, "aws", "log", "conveyor", "conveyor-worker", "log:error",
                 f"WARN claim failed after {ms}ms", 1) for ms in (3000, 3001, 2999)]
    [a] = detect.from_events(sig(evs))
    assert "(x3)" in a.detail


def test_newly_blocked_edges():
    nodes = {"api": Node("api", "conveyor", "conveyor", "Rollout"),
             "pg": Node("pg", "data", "data", "StatefulSet")}
    before = Topology("aws", nodes, [Edge("api", "pg", "5432", "env", True)])
    now = Topology("aws", nodes, [Edge("api", "pg", "5432", "env", False)])
    [a] = detect.from_topology(before, now)
    assert (a.component, a.signal, a.service) == ("api", "edge-blocked", "conveyor")
    assert detect.from_topology(now, now) == []  # already blocked before: not news


def test_users_decide_when_the_incident_started():
    results = [Result(t, "conveyor", "enqueue", 201 if t < 150 else 503, 5.0)
               for t in range(0, 300, 1)]
    d = detect.detect(sig(), results)
    assert d.onset is not None and 135 <= d.onset <= 150
    assert all(a.user_facing for a in d.symptoms())


def test_no_user_symptoms_means_no_onset():
    results = [Result(t, "hello", "get", 200, 5.0) for t in range(0, 300)]
    assert detect.detect(sig(), results).onset is None


def test_ingress_series_are_user_facing():
    s = Series("error_ratio", "aws", "conveyor", "ingress/conveyor",
               pts([0, 0, 0, 0, 0, 0, 0.9, 0.9, 0.9, 0.9]))
    [a] = detect.from_series(sig(series=[s]))
    assert a.user_facing


def test_a_warning_that_began_before_the_window_is_a_standing_condition():
    evs = [Event(-500, "aws", "k8s", "hello", "hello", "FailedGetResourceMetric", "hpa", 90)]
    assert detect.from_events(sig(evs)) == []


def test_a_bad_series_that_appears_part_way_through_counts():
    late = pts([0.8, 0.9, 0.85, 0.9], start=150)
    t, detail, _ = detect.series_anomaly("cpu_throttled", late, end=210, start=0)
    assert t == 150 and "appeared" in detail
    # a new pod's memory appearing is just a new pod
    assert detect.series_anomaly("memory_bytes", pts([2e8] * 4, start=150), end=210, start=0) is None


def test_a_dip_that_recovers_is_an_anomaly():
    # two pods hung, kubernetes restarted them, they came back
    values = [1, 1, 1, 1, 1, 1, 0, 0, 1, 1]
    t, detail, _ = detect.series_anomaly("scrape_up", pts(values), end=150)
    assert t == 90 and "then recovered" in detail


def test_a_one_point_blip_is_not():
    assert detect.series_anomaly("scrape_up", pts([1, 1, 1, 1, 0, 1, 1, 1, 1]), end=135) is None
