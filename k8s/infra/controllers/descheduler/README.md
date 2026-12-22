# descheduler

Kubernetes descheduler (`kubernetes-sigs/descheduler`): re-balances pods across the workers.

Why: the scheduler decides only when a pod is created. After a worker outage everything is recreated on the first worker that is
back and nothing moves it back (2026-12-21: work-00 89 % of memory requested, work-01 35 %, DB replicas pending).

What it does (every 10 min, `values.yaml`): `LowNodeUtilization` on pod requests (under-used < 50 % cpu / 45 % memory / 30 % pods,
over-used > 70 / 65 / 50), `RemovePodsViolatingTopologySpreadConstraint` (hard spreads) and `RemoveDuplicates`. Only pods that fit
elsewhere (`nodeFit`), older than 15 min, never CloudNativePG instances, never a pod that mounts an `hdd-media`/`hdd` volume (the shared ReadWriteOnce `media-data` of
Sonarr/Radarr/qBittorrent/Bazarr/Jellyfin, Frigate's recordings: they must stay on the node that has it) and never the
stateful/critical namespaces listed in `values.yaml`.

## Dry run, then enforce

It ships with `--dry-run`: it logs what it would evict and evicts nothing.

```
kubectl -n kube-system logs deploy/descheduler | grep -i -E "evict|would"
```

When the log shows only moves you accept (typically a few pods from `prod-work-00` to `prod-work-01`), delete the `dry-run:` line in
`values.yaml`.

## Tuning

- Move more or less: `thresholds` / `targetThresholds` in `values.yaml`.
- Protect an app: add its namespace to the shared exclude list (`&skip`) in `values.yaml`. Pods labelled `cnpg.io/cluster` (CloudNativePG) are always protected.
- Metrics: `descheduler_pods_evicted_total` (ServiceMonitor enabled).
