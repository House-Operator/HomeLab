# k8s/ — GitOps platform (Argo CD)

Applications are managed by **Argo CD**, pulled from this repo. (Infrastructure — the
Talos VMs — is managed separately by OpenTofu + GitHub Actions; see `tofu/` and `docs/ci.md`.)

## Layout
One directory per app — see **[CONVENTIONS.md](CONVENTIONS.md)** (layout, how to add/remove an
app, image pinning, Renovate).
```
k8s/
├── CONVENTIONS.md
├── bootstrap/            # one-time cluster bring-up runbook (README.md)
├── clusters/prod/
│   ├── project.yaml      # AppProject "homelab"             (synced by root)
│   └── root.yaml         # app-of-apps root Application      (applied by hand)
├── _shared/              # non-synced templates (ghcr-pull seal command)
├── infra/<category>/<unit>/{application*.yaml,values*.yaml,manifests*/}
└── apps/<category>/<unit>/{application*.yaml,values*.yaml,manifests*/}
```

**Versions** live only in each unit's `application.yaml` (chart `targetRevision`) and its
`values.yaml` / `manifests/` (images, `tag@sha256`); Renovate opens one PR per unit.

## Public exposure (automatic)
`cloudflared` (your migrated Cloudflare Tunnel) forwards all hostnames to the shared Cilium
Gateway; `external-dns` watches HTTPRoutes and auto-creates proxied CNAMEs to the tunnel.
**Publish a service = add an HTTPRoute** in the owning unit's `manifests/` (or `infra/network/http-routes/` for
charts without route support — see its README). Set your real domain in place of `example.com` and the tunnel UUID in place of
`REPLACE_TUNNEL_ID`. Protect admin UIs with Cloudflare Access.

## Conventions
- **Secrets:** Sealed Secrets only; plaintext never committed. kubeseal targets
  `--controller-namespace kube-system --controller-name sealed-secrets-controller`.
- **TLS:** internal CA via cert-manager (`internal-ca` ClusterIssuer); all Gateway certificates are explicit in
  `k8s/infra/network/gateway/manifests/certificates.yaml` (no gateway shim). Routes and the `*.lan` certificate come from
  `access/exposure.yaml` (see `docs/exposure.md`).
- **LoadBalancer VIPs:** Cilium L2 from the 10.10.4.60–90 pool (VLAN 4).
- **Storage:** default StorageClass `nvme` → Proxmox `local-zfs`.

See `bootstrap/README.md` for the bring-up order.
