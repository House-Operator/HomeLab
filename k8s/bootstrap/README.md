# Cluster bootstrap — prod

One-time manual steps to take a freshly provisioned Talos cluster (from
`tofu apply`) to a fully self-managing GitOps platform. After this, Argo CD manages
everything — including Cilium and Argo CD itself — from Git.

**Why manual at all?** The cluster boots with `cni: none` and `proxy.disabled: true`
(Talos config), so nothing schedules until Cilium is installed, and Argo CD can't run
without a CNI. So Cilium → Argo CD are installed by hand once, then *adopted* by Argo CD
(identical chart versions + values, so they show as in-sync, not reinstalled).

## Automated (recommended): the bootstrap tool
`uv run --package homelab-bootstrap homelab-bootstrap run secrets.yaml.gpg --phase platform` (see `hack/bootstrap/README.md`)
does every step below from the operator machine: pulls the kubeconfig from the tofu state, applies the
Gateway CRDs, installs Cilium then Argo CD (versions read from their Applications), wires Argo CD's
repo access via the **GitHub App**, **restores the Sealed Secrets key from R2 before the root app**
and applies the root app-of-apps. It is idempotent, so re-running is safe. It replaces the former
`bootstrap` workflow and `scripts/dr-cold-start.sh`.

**Prereq — the GitHub App** (Argo CD reads this PRIVATE repo through it; the same App also registers
the runner). Its id, installation id and private key live in the tool's encrypted input file:
1. GitHub → Settings → Developer settings → **GitHub Apps → New GitHub App**. Permissions:
   **Repository → Contents: Read-only**; **Organization → Self-hosted runners: Read and write**
   (only for automatic runner registration). No webhook.
2. Note the **App ID**; generate a **private key** (`.pem`).
3. **Install** it on `House-Operator/HomeLab`. From the install URL (`.../installations/<id>`) note
   the **Installation ID**.

The manual steps below are the reference the tool automates (and a fallback).

## Prerequisites
- `tofu apply` completed (the kubeconfig and talosconfig are tofu outputs, not files).
- `helm`, `kubectl`, `kubeseal` on PATH (see `.mise.toml`).

```sh
# from tofu/clusters/prod (state: see docs/ci.md → State), write the kubeconfig outside the repo
(cd tofu/clusters/prod && tofu output -raw kubeconfig) > ~/.kube/homelab-prod && chmod 600 ~/.kube/homelab-prod
export KUBECONFIG=~/.kube/homelab-prod
kubectl get nodes   # expect 4 nodes, all NotReady (no CNI yet)
```

## 1. Gateway API CRDs (so Cilium's gateway controller can register)
```sh
kubectl apply --server-side -f k8s/infra/network/gateway-api-crds/manifests/standard-install-v1.6.3.yaml
```

## 2. Cilium — the CNI + kube-proxy replacement
```sh
helm repo add cilium https://helm.cilium.io && helm repo update
# ServiceMonitors are enabled in values.yaml but their CRD (from kube-prometheus-stack)
# does not exist yet — disable them for this one-time install; Argo re-enables them
# after monitoring is up.
helm install cilium cilium/cilium --version 1.20.5 \
  --namespace kube-system -f k8s/infra/network/cilium/values.yaml \
  --set prometheus.serviceMonitor.enabled=false \
  --set operator.prometheus.serviceMonitor.enabled=false \
  --set hubble.metrics.serviceMonitor.enabled=false

kubectl wait --for=condition=Ready nodes --all --timeout=5m    # nodes go Ready
kubectl -n kube-system rollout restart deploy cilium-operator  # pick up Gateway API CRDs
```

## 3. Argo CD — the GitOps seed
```sh
helm repo add argo https://argoproj.github.io/argo-helm && helm repo update
helm install argocd argo/argo-cd --version 10.20.4 \
  --namespace argocd --create-namespace -f k8s/infra/controllers/argocd/values.yaml
kubectl -n argocd rollout status deploy/argocd-server
```

## 4. Give Argo CD read access to this PRIVATE repo (before the root app syncs)
Using the **GitHub App** created above (App ID, Installation ID, private-key PEM):
```sh
kubectl create secret generic repo-homelab -n argocd \
  --from-literal=type=git \
  --from-literal=url=https://github.com/House-Operator/HomeLab.git \
  --from-literal=githubAppID='<APP_ID>' \
  --from-literal=githubAppInstallationID='<INSTALLATION_ID>' \
  --from-file=githubAppPrivateKey=<path-to-app.pem>
kubectl -n argocd label secret repo-homelab argocd.argoproj.io/secret-type=repository
```
> This one secret is bootstrapped by hand (Sealed Secrets isn't running yet). Everything
> else uses Sealed Secrets once the controller is up. The App has read-only Contents
> scope on this repo only — no PAT tied to a user account.

## 5. Hand control to Argo CD (app-of-apps)
```sh
kubectl apply -f k8s/clusters/prod/project.yaml
kubectl apply -f k8s/clusters/prod/root.yaml
```
Argo CD now syncs every per-app `application*.yaml` (see `k8s/CONVENTIONS.md`) in sync-wave order:
Cilium (-5) → Argo CD self / Gateway CRDs (-4) → cert-manager / sealed-secrets (-3) →
PKI / Proxmox CSI / Gateway (-2). It adopts the hand-installed Cilium + Argo CD.

## 6. Proxmox CSI credentials
Follow `k8s/infra/storage/proxmox-csi/README.md` to seal `proxmox-csi-config` and
commit it. Until then the `proxmox-csi` controller waits (no default StorageClass usable).

## 6b. Platform secrets + placeholders (Phase 4 components)
Argo CD syncs these components, but each waits on a secret / a substitution:
- **cloudflared** — migrate the tunnel: seal `cloudflared-credentials` and replace
  `REPLACE_TUNNEL_ID` in `k8s/infra/network/cloudflared/manifests/deployment.yaml`
  (`k8s/infra/network/cloudflared/README.md`).
- **external-dns** — seal `cloudflare-api-token`; set `example.com` → your zone and
  `REPLACE_TUNNEL_ID` → tunnel UUID in `k8s/infra/network/external-dns/values.yaml`.
- **Grafana** — seal `grafana-admin` (`k8s/infra/monitoring/monitoring-config/README.md`).
- **Gateway/routes** — set `*.example.com` → your domain in the shared Gateway and the
  HTTPRoutes (`k8s/infra/network/{gateway,http-routes}/`).
- **GPU** — verify: a pod with `runtimeClassName: nvidia` requesting `nvidia.com/gpu: 1`
  runs `nvidia-smi` and sees the RTX 4000.

## 7. Back up the Sealed Secrets key (do this once, immediately)
The daily `backup-cluster` workflow captures this key to R2 (restic), and the
bootstrap tool restores it automatically before the controller first starts.
Still keep an **offline copy** in the DR bundle (`scripts/dr-bundle.sh`) as the
break-glass fallback — the manual dump:
```sh
kubectl get secret -n kube-system -l sealedsecrets.bitnami.com/sealed-secrets-key \
  -o yaml > sealed-secrets-key-backup.yaml   # store OUT OF BAND; never commit
```
Lose this key and every committed SealedSecret becomes undecryptable. On a cluster
rebuild, restore it *before* the controller first starts so it adopts the existing
key. Full procedure: `docs/disaster-recovery.md`.

## Access the Argo CD UI (until a Gateway route exists)
```sh
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d; echo
kubectl -n argocd port-forward svc/argocd-server 8080:443   # https://localhost:8080  (user: admin)
```

## Sync-wave reference
| Wave | Apps |
|---|---|
| -10 | `root` (app-of-apps) |
| -5  | `cilium` |
| -4  | `argocd` (self), `cilium-config`, `gateway-api-crds` |
| -3  | `cert-manager`, `sealed-secrets` |
| -2  | `cert-manager-pki`, `proxmox-csi`, `proxmox-csi-extra`, `gateway`, `nvidia-runtimeclass` |
| -1  | `nvidia-device-plugin`, `monitoring-config`, `external-dns-config` |
|  0  | `kube-prometheus-stack`, `external-dns`, `cloudflared` |
|  1  | `http-routes` |
