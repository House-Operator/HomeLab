# Cluster bootstrap — prod

One-time manual steps to take a freshly provisioned Talos cluster (from
`tofu apply`) to a fully self-managing GitOps platform. After this, Argo CD manages
everything — including Cilium and Argo CD itself — from Git.

**Why manual at all?** The cluster boots with `cni: none` and `proxy.disabled: true`
(Talos config), so nothing schedules until Cilium is installed, and Argo CD can't run
without a CNI. So Cilium → Argo CD are installed by hand once, then *adopted* by Argo CD
(identical chart versions + values, so they show as in-sync, not reinstalled).

## Prerequisites
- `tofu apply` completed; kubeconfig + talosconfig written under `tofu/clusters/prod/`.
- `helm`, `kubectl`, `kubeseal` on PATH (see `.mise.toml`).

```sh
export KUBECONFIG="$PWD/tofu/clusters/prod/kubeconfig"
kubectl get nodes   # expect 4 nodes, all NotReady (no CNI yet)
```

## 1. Gateway API CRDs (so Cilium's gateway controller can register)
```sh
kubectl apply --server-side -f k8s/infra/network/gateway-api/crds/standard-install-v1.6.3.yaml
```

## 2. Cilium — the CNI + kube-proxy replacement
```sh
helm repo add cilium https://helm.cilium.io && helm repo update
helm install cilium cilium/cilium --version 1.20.5 \
  --namespace kube-system -f k8s/infra/network/cilium/values.yaml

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
Create a **read-only** GitHub fine-grained PAT (or deploy key) for `ogizhelev/HomeLab`:
```sh
kubectl -n argocd create secret generic repo-homelab \
  --from-literal=type=git \
  --from-literal=url=https://github.com/ogizhelev/HomeLab.git \
  --from-literal=username=ogizhelev \
  --from-literal=password='<GITHUB_READONLY_PAT>'
kubectl -n argocd label secret repo-homelab argocd.argoproj.io/secret-type=repository
```
> This one secret is bootstrapped by hand (Sealed Secrets isn't running yet). Everything
> else uses Sealed Secrets once the controller is up.

## 5. Hand control to Argo CD (app-of-apps)
```sh
kubectl apply -f k8s/clusters/prod/project.yaml
kubectl apply -f k8s/clusters/prod/root.yaml
```
Argo CD now syncs every Application under `k8s/clusters/prod/apps/` in sync-wave order:
Cilium (-5) → Argo CD self / Gateway CRDs (-4) → cert-manager / sealed-secrets (-3) →
PKI / Proxmox CSI / Gateway (-2). It adopts the hand-installed Cilium + Argo CD.

## 6. Proxmox CSI credentials
Follow `k8s/infra/storage/proxmox-csi/extra/README.md` to seal `proxmox-csi-config` and
commit it. Until then the `proxmox-csi` controller waits (no default StorageClass usable).

## 7. Back up the Sealed Secrets key (do this once, immediately)
```sh
kubectl get secret -n kube-system -l sealedsecrets.bitnami.com/sealed-secrets-key \
  -o yaml > sealed-secrets-key-backup.yaml   # store OUT OF BAND; never commit
```
Lose this key and every committed SealedSecret becomes undecryptable. On a cluster
rebuild, restore it *before* the controller first starts so it adopts the existing key.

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
| -2  | `cert-manager-pki`, `proxmox-csi`, `proxmox-csi-extra`, `gateway` |
