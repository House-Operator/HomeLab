# Monitoring secrets/extras

Argo CD syncs this directory (app `monitoring-config`). Commit the **Grafana admin**
Sealed Secret here — plaintext never goes in git.

```sh
kubectl create secret generic grafana-admin -n monitoring \
  --from-literal=admin-user=admin \
  --from-literal=admin-password='<STRONG_PASSWORD>' \
  --dry-run=client -o yaml \
| kubeseal --controller-namespace kube-system --controller-name sealed-secrets-controller \
    --format yaml > grafana-admin.sealedsecret.yaml
# commit grafana-admin.sealedsecret.yaml here; the controller unseals it to Secret
# "grafana-admin", which grafana.admin.existingSecret references.
```
Until this exists, the Grafana pod waits for the `grafana-admin` secret.
