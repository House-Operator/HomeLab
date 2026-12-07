# k3d PR validation

Ephemeral [k3d](https://k3d.io) replica of the HomeLab GitOps stack that runs on a
GitHub-hosted `ubuntu-latest` runner. ArgoCD syncs the repo and we assert it
actually deploys and comes up — with **every credential mocked** and **no
dependency on the homelab LAN / Vault / Proxmox / GPU**. Driven by
[`.github/workflows/k3d-validate.yaml`](../../.github/workflows/k3d-validate.yaml)
on every PR to `main`.

> This is a `does-it-deploy-and-run` gate on top of the offline kubeconform/yaml
> checks. Keep it **non-required** in branch protection until it's reliably green;
> it is expected to need CI iteration (the full stack can't be run locally without
> Docker). Build/iterate per the phases in the plan.

## How it works

1. **`k3d.yaml`** — single-node k3d (flannel + klipper LB, Traefik disabled),
   sized for the runner.
2. **`bootstrap.sh`** — creates the cluster and installs the pieces ArgoCD expects
   to pre-exist on this runner:
   - an `nvme` StorageClass aliased to `local-path` (so every `storageClassName:
     nvme` PVC binds unchanged),
   - **nginx-gateway-fabric** as the Gateway API controller (substitute for
     Cilium's gateway; Cilium itself is skipped — see below),
   - the **sealed-secrets** controller (chart version read from the repo's
     `sealed-secrets` Application so a bump is exercised; adopts the repo app) — we
     `kubeseal --fetch-cert` it,
   - **Kyverno** + the mutation policy in `policies/`,
   - **ArgoCD** (chart version read from the repo's `argocd` Application; the app
     self-manages it afterward).

   Component versions the repo pins (sealed-secrets, argo-cd charts, Gateway API
   CRDs) are **read from `k8s/`**, not hardcoded — so bumping one in the repo is
   actually tested here (install/pull fails loudly if the new version is broken).
   Only CI-only substitutes with no repo equivalent (nginx-gateway-fabric, Kyverno,
   k3d/k3s) stay pinned in the script/workflow.
3. **`patch-repo.sh`** — builds a CI **mirror branch** (`ci/k3d/<pr>`): re-seals
   mock secrets, points every `HomeLab.git` source at the mirror, and applies the
   git-content patches (Vault dev mode,
   Frigate CPU, nvidia RuntimeClass → `runc`, GPU nodeSelector strips, Gateway
   class). ArgoCD's `root` is pointed at this branch.
4. **`reseal-secrets.sh`** — scans every `*.sealedsecret.yaml` and re-seals a
   **fake-valued** Secret (same name/namespace/keys) against the CI controller's
   cert, so the real seal→unseal path runs. No real secret ever exists.
5. **`validate.sh`** — one wave-ordered `argocd app sync` (core mode, no login),
   then gates on per-app **Health** and runs HTTP/MQTT smoke tests. Diagnostics
   are dumped and uploaded on failure.

### Credentials are mocked
The committed SealedSecrets are encrypted to the **prod** key and can never be
unsealed in CI. We don't try — `reseal-secrets.sh` replaces them with fakes sealed
to the CI controller's own key. Values are obvious junk (`ci-mock-not-a-real-secret`,
`{}`, a dummy ghcr dockerconfig). Nothing talks to live data.

### Substitution split (files vs Kyverno)
- **Files (`patch-repo.sh`)** carry what ArgoCD reads as git content or what lives
  inside config blobs: re-sealed secrets, `targetRevision`, Vault dev-mode, Frigate
  CPU detector/image, the nvidia RuntimeClass handler, GPU nodeSelectors on the
  known GPU apps, Gateway class.
- **Kyverno (`policies/`)** does one object-level, **pattern-based** CEL
  `MutatingPolicy` (`policies.kyverno.io/v1`, Kyverno 1.20+) that scales to *future*
  apps automatically: stub unpullable/hardware images with `pause` (autogen
  disabled so it only touches real Pods, not controller templates). PVCs are left
  at their requested size — `local-path` doesn't enforce it, so they bind fine on
  the runner and a short CI run never fills the disk. GPU scheduling for the current
  GPU apps is handled by file patches in `patch-repo.sh`.

## Scalability — adding a new app

| You add… | What you do |
|---|---|
| A new `Application` under `k8s/clusters/prod/apps/` | **Nothing** — `root` auto-discovers it; it syncs at the mirror ref. |
| A new `*.sealedsecret.yaml` | **Nothing** — it's auto re-sealed with fake values. |
| An app using GPU / a big PVC / a private-registry image / a `cilium` Gateway | **Nothing** — covered by the pattern-based Kyverno policies + generic patches. |
| An app that can't be Healthy even stubbed | **One line** — annotate its Application `k3d-validate.homelab/expect: degraded` (synced, excluded from the gate) or `skip` (removed from the mirror, e.g. Cilium which would break k3d networking). |

The only hardcoded knowledge is generic *patterns* and these per-Application
annotations — never a roster inside the scripts.

## Current `expect` annotations
- **skip** (removed from mirror): `cilium`, `cilium-config` (break k3d networking),
  `proxmox-csi`, `proxmox-csi-extra` (Proxmox-only; the latter also redefines the
  `nvme` StorageClass).
- **degraded** (synced, not gated): `nvidia-device-plugin`, `nvidia-gpu-exporter`,
  `pve-exporter`, `cloudflared`, `external-dns*`, `nebula-sync`,
  `uptimerobot-operator`, `temp-network`, `bulsatcom`, `lpr-management`.

## Run locally (needs Docker + the CLIs)
```sh
./hack/k3d/bootstrap.sh      # create cluster, install, push mirror, apply root
./hack/k3d/validate.sh       # sync + health + smoke
k3d cluster delete homelab-ci
```
