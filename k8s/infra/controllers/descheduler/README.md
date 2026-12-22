# descheduler

Kubernetes descheduler (`kubernetes-sigs/descheduler`): re-balances pods across the workers.

Why: the scheduler decides only when a pod is created. After a worker outage everything is recreated on the first worker that is
back and nothing moves it back (2026-12-21: work-00 89 % of memory requested, work-01 35 %, DB replicas pending).

What it does (every 10 min, `values.yaml`): `LowNodeUtilization` on pod requests (under-used < 50 % cpu / 45 % memory / 30 % pods,
over-used > 70 / 65 / 50), `RemovePodsViolatingTopologySpreadConstraint` (hard spreads) and `RemoveDuplicates`. Only pods that fit
elsewhere (`nodeFit`), older than 15 min (pods with an `emptyDir` are evictable: it only holds scratch), never CloudNativePG instances, never a pod that mounts an `hdd-media`/`hdd` volume (the shared ReadWriteOnce `media-data` of
Sonarr/Radarr/qBittorrent/Bazarr/Jellyfin, Frigate's recordings: they must stay on the node that has it) and never the
stateful/critical namespaces listed in `values.yaml`.

## Operation

It enforces (the dry run of 2026-12-22 showed only duplicates and small controllers). At most 4 evictions per node and 2 per namespace
per 10 min cycle, so a big imbalance converges over a few cycles. Everything except the namespaces and pods listed above is balanced,
including Home Assistant, esphome, Grafana and Prometheus: a move is a short restart, and only happens while a node is above the
target thresholds.

```
kubectl -n kube-system logs deploy/descheduler | grep -i -E "evicted|classified"
```

Back to log-only: add `dry-run:` under `cmdOptions` in `values.yaml`.

## Tuning

- Move more or less: `thresholds` / `targetThresholds` in `values.yaml`.
- Protect an app: add its namespace to the shared exclude list (`&skip`) in `values.yaml`. Pods labelled `cnpg.io/cluster` (CloudNativePG) are always protected.
- Metrics: `descheduler_pods_evicted_total` (ServiceMonitor enabled).
