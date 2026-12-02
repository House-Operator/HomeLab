# k8s/ — GitOps platform (Argo CD)

Applications are managed by **Argo CD**, pulled from this repo. (Infrastructure — the
Talos VMs — is managed separately by OpenTofu + GitHub Actions; see `tofu/` and `docs/ci.md`.)

## Layout
```
k8s/
├── bootstrap/            # one-time cluster bring-up runbook (README.md)
├── clusters/prod/
│   ├── project.yaml      # AppProject "homelab"            (applied in bootstrap)
│   ├── root.yaml         # app-of-apps root Application     (applied in bootstrap)
│   └── apps/             # one Argo CD Application per platform component
└── infra/
    ├── controllers/{argocd,cert-manager,sealed-secrets}/
    ├── network/{cilium,gateway-api}/
    └── storage/proxmox-csi/
```

**Add a platform component:** drop its values/manifests under `infra/…` and add one
Application CR under `clusters/prod/apps/`. The `root` app (recurse) picks it up.

**Add dev later:** copy `clusters/prod` → `clusters/dev`, adjust values, point a new root
app at `clusters/dev/apps/`.

## Component versions (pinned; Renovate proposes bumps)
| Component | Source | Version |
|---|---|---|
| Cilium | helm cilium/cilium | 1.20.5 |
| Argo CD | helm argo/argo-cd | 10.20.4 (app v3.6.4) |
| cert-manager | helm jetstack/cert-manager | v1.21.3 |
| Sealed Secrets | helm sealed-secrets/sealed-secrets | 2.22.0 (app v0.41.2) |
| Proxmox CSI | OCI ghcr.io/sergelogvinov/charts/proxmox-csi-plugin | 0.5.17 (app v0.23.0) |
| Gateway API CRDs | vendored standard channel | v1.6.3 (matches Cilium 1.20) |
| NVIDIA device-plugin | helm nvdp/nvidia-device-plugin | 0.20.2 |
| kube-prometheus-stack | helm prometheus-community/kube-prometheus-stack | 94.4.0 |
| external-dns | helm external-dns/external-dns | 1.24.0 |
| cloudflared | image cloudflare/cloudflared (digest-pinned) | 2026.11.2 |

## Public exposure (automatic)
`cloudflared` (your migrated Cloudflare Tunnel) forwards all hostnames to the shared Cilium
Gateway; `external-dns` watches HTTPRoutes and auto-creates proxied CNAMEs to the tunnel.
**Publish a service = add an HTTPRoute** under `infra/network/gateway-api/routes/` (see its
README). Set your real domain in place of `example.com` and the tunnel UUID in place of
`REPLACE_TUNNEL_ID`. Protect admin UIs with Cloudflare Access.

## Conventions
- **Secrets:** Sealed Secrets only; plaintext never committed. kubeseal targets
  `--controller-namespace kube-system --controller-name sealed-secrets-controller`.
- **TLS:** internal CA via cert-manager (`internal-ca` ClusterIssuer); the shared Gateway
  gets its cert via the cert-manager gateway shim.
- **LoadBalancer VIPs:** Cilium L2 from the 10.10.4.60–90 pool (VLAN 4).
- **Storage:** default StorageClass `nvme` → Proxmox `local-zfs`.

See `bootstrap/README.md` for the bring-up order.
