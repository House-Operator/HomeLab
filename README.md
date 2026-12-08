# HomeLab

GitOps-managed **Talos Linux** Kubernetes on a single **Proxmox** host (HP Z8), with
**OpenTofu** for infrastructure (driven by **GitHub Actions**) and **Argo CD** for applications.

See [`docs/architecture.md`](docs/architecture.md) for the full design and diagram.

## What lives where

| Path | Purpose |
|---|---|
| `tofu/modules/talos-cluster/` | Reusable module: Talos VMs on Proxmox + machine config + bootstrap |
| `tofu/clusters/prod/` · `dev/` | Per-cluster inputs (node map, versions, Proxmox target). **Add a worker = one entry in `talos_nodes.auto.tfvars`** |
| `.github/workflows/` | CI: `tofu plan` on PR, `tofu apply` on merge (self-hosted runner), manifest validation |
| `k8s/bootstrap/` | One-time cluster bring-up runbook (Argo CD seed + root) |
| `k8s/clusters/<name>/` | Argo CD `root` app-of-apps + AppProject per cluster |
| `k8s/infra/<category>/<unit>/` | Platform units: Argo CD (self-managed), Cilium, cert-manager, Sealed Secrets, Proxmox CSI, cloudflared, monitoring, NVIDIA |
| `k8s/apps/<category>/<unit>/` | Workloads. **Add an app = add a dir** with `application.yaml` — see [`k8s/CONVENTIONS.md`](k8s/CONVENTIONS.md) |

## Golden rules

- **Infra is GitHub Actions' job; apps are Argo CD's job.** They never overlap.
- **No plaintext secrets in Git.** App secrets → Sealed Secrets (ciphertext, safe to commit). Talos PKI → encrypted OpenTofu state only. `kubeconfig`/`talosconfig` are regenerated, never committed (see `.gitignore`).
- **Clusters live on VLAN 4** (10.10.4.0/24, shared with IoT) — see the security notes in the architecture doc for the control-plane hardening this requires.

## Quick start (operators)

```bash
mise install                 # install pinned toolchain (talosctl, tofu, kubeseal, ...)
# Phase 0 host prep, then:
cd tofu/clusters/prod && tofu init && tofu apply   # provision the Talos VMs
# then seed Argo CD (see k8s/bootstrap/README.md)
```

Full step-by-step: `docs/architecture.md` → "Build roadmap".
