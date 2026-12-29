# HomeLab Architecture

GitOps-managed Talos Kubernetes on a single Proxmox host (HP Z8). This document is the
"what is what": the topology, the component responsibilities, the network/security model,
and the build order.

## 1. Topology

```mermaid
flowchart TB
  subgraph GH["GitHub — House-Operator/HomeLab (public)"]
    REPO[(Repo: tofu/ + k8s/ + .github/)]
    ACT[GitHub Actions\ntofu plan/apply + validate]
  end
  CF[Cloudflare Tunnel + domain]
  subgraph MT["MikroTik — VLAN-aware bridge + firewall / bridge-filter"]
    V4[VLAN4 10.10.4.0/24 · IoT + clusters]
    V6[VLAN6 10.10.6.0/24 · mgmt/admin]
    IOT[(IoT devices + cameras)]
  end
  subgraph Z8["HP Z8 'hp' @10.10.6.5 — Proxmox 9.3 (64c / 62G, ZFS rpool, Quadro RTX 4000)"]
    BR[vmbr0 VLAN-aware on bond0 LACP]
    subgraph PROD["Talos cluster: prod (VLAN4)"]
      CP1[control-plane .11]
      W1[worker .12]
      W2[worker .13]
      WG[GPU worker .14\nRTX 4000 passthrough]
    end
  end
  subgraph K8S["Per-cluster Kubernetes platform"]
    CIL[Cilium CNI\nL2 LB-IPAM + host firewall]
    CSI[Proxmox CSI → rpool]
    NVDP[NVIDIA GPU Operator\ntoolkit + CDI + time-slicing]
    ARGO[Argo CD — self-managed]
    SS[Sealed Secrets]
    CM[cert-manager]
    GW[Gateway API]
    CFD[cloudflared]
    FRG[Frigate → GPU]
    OLM[Ollama → GPU]
  end

  ACT -->|provision VMs| BR
  REPO -->|pull / sync| ARGO
  ARGO --> SS & CM & GW & CFD & CIL & CSI & NVDP & FRG & OLM
  NVDP --> WG
  FRG & OLM -->|nvidia.com/gpu| WG
  CFD -. outbound tunnel .-> CF -. HTTPS .-> INET((Internet / you))
  BR --- V4
  CP1 & W1 & W2 & WG --- V4
  FRG <-->|cameras / devices, same L2| IOT
  V6 ==>|6443 / 50000 only| CP1
  IOT -. blocked from node APIs .-x CP1
```

## 2. Responsibilities (the GitOps split)

- **GitHub Actions owns infrastructure.** OpenTofu creates/updates the Talos VMs on Proxmox.
  Changing the node map and merging to `main` is what provisions a worker. Push-based.
- **Argo CD owns applications.** It continuously reconciles everything under `k8s/` into the
  cluster — including **itself** (seeded once, then self-managed via recursive ApplicationSets).
  Pull-based.
- They never overlap: Actions never touches app manifests; Argo CD never touches VMs.

## 3. Infrastructure stack (`tofu/`)

- **Providers:** `bpg/proxmox` (VMs), `siderolabs/talos` (machine config/bootstrap/kubeconfig),
  `hashicorp/http` (Image Factory). Pin to latest stable at build time (avoid the `siderolabs/talos` alpha).
- **Image:** Talos **v1.14.7** via the [Image Factory](https://factory.talos.dev). Two schematics:
  a **base** one (`qemu-guest-agent` extension) for most nodes, and an **NVIDIA** one
  (`nonfree-kmod-nvidia-production` + `nvidia-container-toolkit-production`) for the GPU worker.
- **Node map:** `tofu/clusters/prod/talos_nodes.auto.tfvars` is a single map; `machine_type`
  (`controlplane`/`worker`) and `gpu = true` discriminate behaviour. **One entry = one VM.**
- **State:** OpenTofu native state encryption. State holds the Talos PKI/CA + kubeconfig, so it is
  **never** committed in plaintext.

## 4. Platform stack (`k8s/`)

| Component | Role |
|---|---|
| **Cilium** | CNI (kube-proxy-less), L2 LoadBalancer (LB-IPAM pool `10.10.4.60–.90`), and **host firewall** protecting node APIs |
| **Proxmox CSI** | PersistentVolumes on ZFS `rpool` (StorageClass `nvme`, default) and on the HDD pool `hdd` (StorageClass `hdd`, opt-in, dataset `hdd/k8s/prod`); unimportant/write-heavy data is on NFS (`jbod-nfs`, below) |
| **Argo CD** | GitOps engine; self-managed; one instance per cluster |
| **Sealed Secrets** | Encrypted-in-Git app secrets; per-cluster key generated on first controller start; backed up daily by the `backup-cluster` workflow (restic→R2) and to the offline bundle, and restored into `kube-system` before the controller first starts during recovery (see `docs/disaster-recovery.md`) |
| **cert-manager** | Internal CA / TLS for in-cluster services |
| **CloudNativePG** | PostgreSQL operator (`cnpg-system`); apps declare a `Cluster` in their own namespace (first: Home Assistant recorder in `haos`) |
| **Home Assistant** (`haos`) | HA Container + code-server sidecar, recorder on CloudNativePG, LAN IP `10.10.4.63`; replaces the HAOS VM (rolled out in steps, see `k8s/apps/home/home-assistant/README.md`) |
| **ESPHome / MQTT Explorer** (`esphome`, `mqtt-explorer`) | ESPHome Device Builder and MQTT Explorer, in the `haos` namespace next to Home Assistant, each with its own route, LAN-only; replace the HAOS add-ons. Reached at `https://esphome.hass.lan/` and `https://mqtt.hass.lan/` (and code-server at `https://code.hass.lan/`) through the authentik login in front of them (below) |
| **authentik** (`authentik`, `authentik-db`) | The one SSO: OIDC provider for Kubernetes (kubelogin, PKCE), Argo CD, Vault and Grafana, and — through its embedded proxy outpost — the login in front of tools without OIDC of their own (one `*.hass.lan` host per tool, backends accept traffic only from the authentik pods via NetworkPolicy). Sign-in is GitHub-only (org teams → groups; the login page redirects straight to GitHub). All configuration is blueprints in Git, generated from `access/access.yaml`; state (users, passkeys, sessions) is in a 2-instance CloudNativePG cluster. Public at `auth.ogizhelev.com`. Audit + break-glass: [auth-audit.md](auth-audit.md) |
| **Access model** | GitHub team → role for k8s RBAC, Argo CD, Vault and Grafana, defined once in `access/access.yaml` and rendered into each system's native config (`hack/lint/access.py`); see [access.md](access.md) |
| **Gateway API** | North-south routing in front of apps |
| **cloudflared** | Outbound tunnel for external access via your domain (migrated off the old LXC) |
| **NVIDIA GPU Operator** | Installs the container toolkit (CDI + NRI; Talos 1.15's extension no longer ships it) and the device plugin, which advertises the RTX 4000 with **time-slicing** so Frigate + Ollama share it |

## 5. Network & addressing

- **Both clusters live on VLAN 4** (`10.10.4.0/24`, shared with IoT), so pods reach IoT devices
  natively (same L2, masqueraded to the node IP) — no cross-VLAN routing.
- **Static IPs** (below the DHCP pool `.100–.250`):

  | Purpose | IP |
  |---|---|
  | prod k8s API VIP | `10.10.4.16` |
  | prod control-plane | `10.10.4.11` |
  | prod workers (general) | `10.10.4.12`, `.13` |
  | prod GPU worker | `10.10.4.14` |
  | dev VIP / nodes (later) | `10.10.4.20` / `.21–.22` |
  | Cilium LoadBalancer VIP pool | `10.10.4.60–.90` |

- **Admin/mgmt is VLAN 6** (`10.10.6.0/24`); the Proxmox host is `10.10.6.5`.

## 6. Security model

1. **Encrypted OpenTofu state** — Talos PKI + kubeconfig live only there, encrypted.
2. **Sealed Secrets** per cluster — ciphertext is safe in Git; `kubeconfig`/`talosconfig` never committed.
3. **Least-privilege Proxmox API token** (`tofu@pve` + custom role incl. `Mapping.Use` for PCI), not root.
4. **Control plane on a shared IoT L2 — the key risk.** IoT gear is untrusted and can't be
   router-firewalled on the same subnet. Defenses: Talos API **mTLS** + k8s **TLS/RBAC** (primary);
   **Cilium host firewall** restricting node ports `6443/50000/10250` to VLAN 6 + admin IPs;
   optional MikroTik **bridge-filter** L2 ACLs.
5. **prod/dev share a subnet** → isolation is k8s-layer only (separate clusters, Argo CD, and
   Sealed-Secrets keys). Reversible: move dev → VLAN 5 for network isolation.
6. **Repo hardening** — public repo (so nothing secret in it: SealedSecrets only); branch protection; signed commits; secret scanning + push
   protection; read-only deploy token for Argo CD.
7. PSA `restricted` default; least-privilege RBAC; default-deny NetworkPolicies (allow DNS first).
8. Public exposure only through the Cloudflare Tunnel (outbound; no inbound ports).

## 7. GPU (NVIDIA Quadro RTX 4000, Turing, 8 GB)

- PCIe passthrough to the single GPU worker (`hostpci0 = 0000:2d:00`, clean IOMMU group 1).
- Turing has **no MIG**, so Frigate and Ollama **share the GPU via time-slicing** and share its
  8 GB VRAM (no hard isolation) — size Ollama models accordingly.
- **Later:** a second GPU, passed through and **dedicated to Ollama** (un-shared).

## 8. Build roadmap

0. **Prereqs** — install local tools (`mise`); on `hp`: make `vmbr0` VLAN-aware, cap `zfs_arc_max`,
   create the Proxmox token, **enable IOMMU + bind the RTX 4000 to `vfio-pci`** (reboot); MikroTik
   DHCP exclusions for `.10–.22` and `.60–.90`; scaffold + push the repo; branch protection.
1. **CI** — self-hosted GitHub Actions runner (LXC on `hp`, VLAN 6; created + registered by `hack/bootstrap`); workflows + Renovate.
2. **Provision prod** — `tofu apply`: 1 control-plane + 3 workers on VLAN 4; Cilium at bootstrap.
3. **Seed Argo CD** — apply the seed; Argo CD adopts itself + Sealed Secrets + Proxmox CSI.
4. **Platform** — cert-manager, Gateway API, cloudflared (migrate tunnel), NVIDIA GPU Operator, monitoring.
5. **GPU workloads** — Frigate + Ollama on the GPU node.
6. **Security hardening** — host firewall + bridge-filter, PSA, default-deny NetworkPolicies, CI gating.
7. **dev cluster** (after RAM upgrade) — clone the prod pattern on VLAN 4 `.20–.22`.

## 9. Known follow-ups
- 4×4 TB raidz1 pool `hdd` on `hp` (moved from the old host, imported and renamed); Proxmox storage `hdd-prod` = dataset `hdd/k8s/prod` (quota 2T; one child dataset + storage per cluster) → StorageClass `hdd` (opt-in, redundant bulk storage; nothing uses it right now: Frigate and the media library moved to `jbod`). Everything Kubernetes owns on this pool lives under `hdd/k8s/`; `hdd/vm113` (ext4 zvol, the old VM's data) is not Kubernetes' and is protected by a ZFS hold on its snapshot, mounted read-write only in LXC 911.
- Pool `jbod` on `esxi` (no redundancy: stripe of 2×4 TB + 1 TB + 500 GB, ~8.5 TB) for write-heavy, unimportant data. Dataset `jbod/k8s` is exported over NFSv4 on VLAN 4 (esxi `vmbr0.4` = 10.10.4.3) to the k8s nodes → StorageClass `jbod-nfs` (csi-driver-nfs, `k8s/infra/storage/nfs-csi`). Losing one disk loses all of it; never put databases or irreplaceable data there. On it: the Frigate config volume (dynamic) and recordings (static PV `jbod/k8s/frigate-recordings`, 1T), LPR snapshots (`jbod/k8s/lpr-snapshots`, 1G), Prometheus/Grafana, and the config/cache volumes of sonarr, radarr, prowlarr, cleanuparr, seerr, esphome (cache) and mqtt-explorer (dynamic `jbod-nfs`, capped by the 100G refquota of `jbod/k8s`). The media library (downloads + library, one dataset and one mount so hardlinks work) is the static PV `jbod/k8s/media-stack-downloads` (2T quota). The `hdd-media` class is gone (the library lives on `jbod`); `hdd` stays available.
- Second GPU → dedicate to Ollama.
- dev cluster deferred until the RAM upgrade.
