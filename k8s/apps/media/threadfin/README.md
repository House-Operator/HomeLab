# Threadfin - DISABLED

Not needed any more: Jellyfin reads the bulsatcom IPTV gateway directly (M3U + XMLTV, configured by arr-bootstrap in
`k8s/apps/media/media-stack`). The manifests stay here for reference, but nothing deploys them: the root app only picks up
`application*.yaml`, and the Application is stored as `application.yaml.disabled`.

**Cluster clean-up (owner, once).** Argo CD does not prune an Application marked `Prune=false`, so after merging:

```sh
kubectl -n argocd delete application threadfin     # the finalizer removes everything the app created
kubectl delete namespace threadfin                 # then the (empty) namespace
```

**Re-enable:** `git mv application.yaml.disabled application.yaml`, add a `threadfin` entry to `access/exposure.yaml`
(namespace `threadfin`, service `threadfin`, port 34400, scope `lan`, `route_file` in `manifests/`) and run
`python3 -I hack/lint/exposure.py`.
