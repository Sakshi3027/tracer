"""Metric series from each cluster's own prometheus.

Each cluster's prometheus is read through the kubernetes api proxy, so no
port forward is needed, and it still has the cadvisor series (cpu
throttling, memory, oom) that the central one doesn't keep.
"""

from __future__ import annotations

import json
import urllib.parse

from tracer.signals.model import NAMESPACES, Series, workload_of

PROXY = "/api/v1/namespaces/monitoring/services/http:prometheus-server:80/proxy/api/v1/query_range"
APP_NS = "|".join(NAMESPACES)

# ingress name -> the service users think of it as
INGRESS_SERVICE = {"ledger": "ledger", "ledger-activity": "ledger", "conveyor": "conveyor",
                   "hello": "hello", "ledger.orbit.local": "ledger",
                   "activity.orbit.local": "ledger", "conveyor.orbit.local": "conveyor",
                   "hello.orbit.local": "hello"}

# name -> promql. what users see first, then what the pods feel, then what
# each app says about itself
QUERIES = {
    # what users see, at the front door
    # by host as well as ingress: one ingress can serve several hosts, and the
    # service map names entry points by host
    "requests": 'sum by (ingress, host) (rate(nginx_ingress_controller_requests[1m]))',
    "error_ratio": (
        'sum by (ingress, host) (rate(nginx_ingress_controller_requests{status=~"5.."}[1m]))'
        ' / sum by (ingress, host) (rate(nginx_ingress_controller_requests[1m]))'
    ),
    "p95_seconds": (
        'histogram_quantile(0.95, sum by (ingress, host, le) '
        '(rate(nginx_ingress_controller_request_duration_seconds_bucket[1m])))'
    ),
    # what the pods feel
    "scrape_up": f'up{{job="kubernetes-pods", namespace=~"{APP_NS}"}}',
    "cpu_throttled": (
        f'sum by (namespace, pod, container) (rate(container_cpu_cfs_throttled_periods_total'
        f'{{namespace=~"{APP_NS}", container!=""}}[1m]))'
        f' / sum by (namespace, pod, container) (rate(container_cpu_cfs_periods_total'
        f'{{namespace=~"{APP_NS}", container!=""}}[1m]))'
    ),
    "cpu_cores": (
        f'sum by (namespace, pod, container) (rate(container_cpu_usage_seconds_total'
        f'{{namespace=~"{APP_NS}", container!=""}}[1m]))'
    ),
    "memory_bytes": (
        f'max by (namespace, pod, container) (container_memory_working_set_bytes'
        f'{{namespace=~"{APP_NS}", container!=""}})'
    ),
    "oom_events": (
        f'sum by (namespace, pod, container) (increase(container_oom_events_total'
        f'{{namespace=~"{APP_NS}", container!=""}}[1m]))'
    ),
    # what each app says about itself
    "raft_leader": 'max by (namespace, pod) (raft_is_leader)',
    "raft_commits": 'sum by (namespace, pod) (rate(raft_commit_index[1m]))',
    "raft_elections": 'sum by (namespace, pod) (increase(raft_term_changes_total[1m]))',
    "queue_depth": 'sum by (namespace, state) (conveyor_queue_depth)',
    "queue_lag_seconds": 'max by (namespace) (conveyor_queue_lag_seconds)',
    "outbox_unpublished": 'max by (namespace) (ledger_outbox_unpublished)',
    "db_pool_pending": 'max by (namespace, pod) (hikaricp_connections_pending)',
    "app_5xx": (
        'sum by (namespace, pod) (rate(http_server_requests_seconds_count{status=~"5.."}[1m]))'
    ),
}


def label_series(name: str, cloud: str, metric: dict, points) -> Series | None:
    if "ingress" in metric:
        entry = metric.get("host") or metric["ingress"]
        service = INGRESS_SERVICE.get(entry, INGRESS_SERVICE.get(metric["ingress"]))
        component = f"ingress/{entry}"
    else:
        service = NAMESPACES.get(metric.get("namespace", ""))
        pod = metric.get("pod")
        component = workload_of(pod) if pod else metric.get("namespace", "")
        if metric.get("state"):
            component += f"/{metric['state']}"
    if service is None:
        return None  # staging, platform, something tracer doesn't own
    keep = {k: v for k, v in metric.items() if k in ("pod", "container", "state", "ingress", "host")}
    return Series(name, cloud, service, component,
                  [(float(t), float(v)) for t, v in points], keep)


def collect(kube, cloud: str, start: float, end: float, step: int = 15) -> list[Series]:
    out = []
    for name, promql in QUERIES.items():
        qs = urllib.parse.urlencode({"query": promql, "start": start, "end": end, "step": step})
        body = json.loads(kube.kubectl(cloud, "get", "--raw", f"{PROXY}?{qs}"))
        for r in body["data"]["result"]:
            s = label_series(name, cloud, r["metric"], r["values"])
            if s and s.points:
                out.append(s)
    return out
