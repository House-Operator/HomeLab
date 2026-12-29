# k3d PR validation

Ephemeral [k3d](https://k3d.io) replica of the HomeLab GitOps stack that runs on a
GitHub-hosted `ubuntu-latest` runner. ArgoCD syncs the repo and we assert it
actually deploys and comes up — with **every credential mocked** and **no
dependency on the homelab LAN / Vault / Proxmox / GPU**. Driven by
[`.github/workflows/k3d-validate.yaml`](../../.github/workflows/k3d-validate.yaml)
on every PR to `main`.

> This is a `does-it-deploy-and-run` gate on top of the offline kubeconform/yaml
> checks. Its job, **`k3d ArgoCD sync`**, is a **required** status check in the
> `default-branch-hardening` ruleset.
>
> **Fork PRs:** the job is skipped for PRs from forks (their token can't create the
> mirror branch), and GitHub treats a skipped required check as satisfied — so a
> fork PR is *not* deployment-tested. Review fork PRs accordingly (or re-push the
> change from a branch in this repo to get the k3d run).

## Where it runs

| When | Workflow → job (runner) | What runs |
|---|---|---|
| PR to `main` from a branch of this repo, every merge-queue entry, manual dispatch | `k3d-validate` → **`k3d ArgoCD sync`** (GitHub-hosted `ubuntu-latest`, 45 min) | `uv run k3d-ci install-k3d` → `bootstrap` → `validate`, then always `diagnostics` (uploaded as the `k3d-diagnostics` artifact) and `teardown` |
| Every PR and merge-queue entry | `pr-validate` → **`python (k3d tooling)`** (behind the required `pr-validate` gate) | `ruff check`, `ruff format --check`, `pyright` (strict) and `pytest` on `hack/k3d` |

## How it works

Everything is one typed Python package, `k3d_ci` (`hack/k3d/src/`), run with
[uv](https://docs.astral.sh/uv/) from the repo root (`pyproject.toml`, `uv.lock`):

1. **`k3d.yaml`** — single-node k3d (flannel + klipper LB, Traefik disabled),
   sized for the runner.
2. **`k3d-ci install-k3d`** — downloads the pinned k3d release binary and refuses it
   unless its SHA-256 matches the digest committed in `k3d_ci/config.py`
   (replaces `curl … install.sh | bash`).
3. **`k3d-ci bootstrap`** — creates the cluster and installs the pieces ArgoCD expects
   to pre-exist on this runner:
   - an `nvme` and a `jbod-nfs` StorageClass aliased to `local-path` (so every `storageClassName:
     nvme` / `jbod-nfs` PVC binds unchanged),
   - **nginx-gateway-fabric** as the Gateway API controller (substitute for
     Cilium's gateway; Cilium itself is skipped — see below),
   - the **sealed-secrets** controller (chart version read from the repo's
     `sealed-secrets` Application so a bump is exercised; adopts the repo app) and
     its public certificate,
   - **Kyverno** + the mutation policy in `policies/`,
   - **ArgoCD** (chart version read from the repo's `argocd` Application; the app
     self-manages it afterward).

   Component versions the repo pins (sealed-secrets, argo-cd charts, Gateway API
   CRDs) are **read from `k8s/`**, not hardcoded — so bumping one in the repo is
   actually tested here (install/pull fails loudly if the new version is broken).
   Only CI-only substitutes with no repo equivalent are pinned in
   `k3d_ci/config.py` (nginx-gateway-fabric, the Kyverno chart, k3d) and `k3d.yaml`
   (k3s). Charts install via `helm --repo` / OCI, so your local Helm repository list
   is never touched, and every call names the `k3d-homelab-ci` context explicitly —
   your current kube context is never used or switched.
4. **The mirror** (`k3d_ci/mirror/`) — built from the **committed** HEAD in a
   throwaway `git worktree` (uncommitted/untracked files never leave the machine):
   - `reseal.py` finds every SealedSecret **by kind** (not filename) and re-seals a
     **fake-valued** Secret (same name/namespace/keys) against the CI controller's
     cert, so the real seal→unseal path runs. No real secret ever exists.
   - `patches.py` applies the git-content patches, in order: every `HomeLab.git`
     source → the mirror branch, Vault dev mode (+ its prod-only PostSync hook
     removed), authentik single replica (+ its database), GPU nodeSelector strips, Gateway class
     `cilium` → `nginx`, and removal of `expect: skip` apps. The GPU Operator
     creates the same `nvidia` RuntimeClass k3s already ships (`handler: nvidia`), so nothing is patched for it.
   - `builder.py` publishes the result as **one commit created by GitHub** (GraphQL
     `createCommitOnBranch`) on `ci/k3d/<pr>-<run_id>-<attempt>`, so it is **signed
     (Verified)** like every other commit in the repo — no signing key and no git
     credentials on the runner. Only `ci/k3d/*` refs can ever be created, updated or
     deleted (`CiRef`). ArgoCD's `root` is pointed at this branch; `teardown`
     deletes it.
5. **`k3d-ci validate`** — reads Application state through the Kubernetes API
   (ArgoCD auto-syncs; nothing drives a sync). Fails closed:
   - the child Applications ArgoCD created must **exactly match** those defined in
     the root-synced `application*.yaml` files (minus `expect: skip`); any missing
     or unexpected app fails the run,
   - every gated app (incl. `root`) must be **Synced + Healthy with no `*Error`
     condition and a succeeded last operation**, for consecutive polls — Health
     alone is not enough, because ArgoCD reports an app whose manifests fail to
     render as Healthy/Unknown with a `ComparisonError`.

   Then advisory HTTP smoke tests (loopback port-forwards; redirects never
   followed), a per-app results table in the job summary, and diagnostics on
   failure.

### Secure by default
- **Secrets are pydantic `SecretStr`, end to end.** The GitHub token (read by
  `Settings` via pydantic-settings), the mock secret values and the Vault dev token
  render as `**********` in every repr, log line and dump, and are unwrapped only
  where used: the `Authorization` header, kubeseal's stdin, the values file.
  Secret environment variables are withheld from every child process.
- **No shell, ever.** Commands are argv lists with resolved executables and
  timeouts (`process.py`); a `SecretStr` can't become an argument by accident.
- **Signed commits only.** GitHub creates and signs the mirror commit; nothing is
  committed or pushed from the runner, and its checkout keeps no credentials.
- **Least privilege.** The token is handed only to `bootstrap` and `teardown`;
  branch writes are confined to `ci/k3d/*`; publishing locally needs `--push`.
- **Supply chain.** `uv.lock` pins every Python package by hash (`uv sync
  --locked`); k3d is SHA-256 pinned; every chart is version-pinned; HTTPS only,
  and authenticated requests never follow redirects.
- **Untrusted text.** Cluster messages are printed between `::stop-commands::`
  markers, so manifest content can't inject GitHub workflow commands.

### Credentials are mocked
The committed SealedSecrets are encrypted to the **prod** key and can never be
unsealed in CI. We don't try — `k3d_ci/mirror/reseal.py` replaces them with fakes
sealed to the CI controller's own key. Values are obvious junk
(`ci-mock-not-a-real-secret`, `{}`, a dummy ghcr dockerconfig). Nothing talks to
live data.

### Substitution split (files vs Kyverno)
- **Files (`k3d_ci/mirror/patches.py`)** carry what ArgoCD reads as git content or
  what lives inside config blobs: re-sealed secrets, `targetRevision`, Vault
  dev-mode, authentik replicas, GPU nodeSelectors on the known GPU apps, Gateway class.
- **Kyverno (`policies/`)** does one object-level, **pattern-based** CEL
  `MutatingPolicy` (`policies.kyverno.io/v1`, Kyverno 1.20+) that scales to *future*
  apps automatically: stub unpullable/hardware images with `pause` (autogen
  disabled so it only touches real Pods, not controller templates), and
  `image-source.yaml` pulls the Argo CD chart's redis from Docker Hub instead of
  ecr-public.aws.com (which rate-limits the runners' shared IPs with a 429). PVCs are left
  at their requested size — `local-path` doesn't enforce it, so they bind fine on
  the runner and a short CI run never fills the disk. GPU scheduling for the current
  GPU apps is handled by file patches in `k3d_ci/mirror/patches.py`.

## Scalability — adding a new app

| You add… | What you do |
|---|---|
| A new unit dir with `application.yaml` (`k8s/CONVENTIONS.md`) | **Nothing** — `root` auto-discovers it; it syncs at the mirror ref. |
| A new `*.sealedsecret.yaml` | **Nothing** — it's auto re-sealed with fake values. |
| An app using GPU / a big PVC / a private-registry image / a `cilium` Gateway | **Nothing** — covered by the pattern-based Kyverno policies + generic patches. |
| An app that can't be Healthy even stubbed | **One line** — annotate its Application `k3d-validate.homelab/expect: degraded` (synced, excluded from the gate) or `skip` (removed from the mirror, e.g. Cilium which would break k3d networking). |
| A new git-content substitution | **One entry** in `default_patches()` (`k3d_ci/mirror/patches.py`) — `SetValues`, `DeleteKeys`, `RemoveFile`, … |
| A new smoke test | **One entry** in `DEFAULT_SMOKE_CHECKS` (`k3d_ci/smoke.py`). |

The only hardcoded knowledge is generic *patterns* and these per-Application
annotations — never a roster inside the code.

## Current `expect` annotations
- **skip** (removed from mirror): `cilium`, `cilium-config` (break k3d networking),
  `proxmox-csi`, `proxmox-csi-extra` (Proxmox-only; the latter also redefines the
  `nvme` StorageClass), `nfs-csi`, `nfs-csi-extra` (NFS on the esxi host; the latter defines `jbod-nfs`).
- **degraded** (synced, not gated): `frigate` (GPU + RTSP cameras),
  `zigbee2mqtt` (USB coordinator), `gpu-operator`, `nvidia-gpu-exporter`,
  `pve-exporter`, `cloudflared`, `external-dns*`, `nebula-sync`,
  `uptimerobot-operator`, `temp-network`, `bulsatcom`, `lpr-management`.

## Other documented exemptions
- **Vault `vault-configure-auth` PostSync hook** — removed in the mirror only. It
  configures the prod HA Vault's real GitHub / GitHub-Actions / authentik OIDC auth, waits
  on the `vault-active` Service (HA mode only) and needs the prod root token, so it
  can't run against the dev-mode Vault. The rest of the `vault` app is gated.

## Run locally (needs Docker, kubectl/helm/kubeseal from `.mise.toml`, and uv)
The mirror is built from your **committed and pushed** HEAD (GitHub creates the
mirror commit on top of it) and published as a **public** `ci/k3d/local-<epoch>`
branch, so `bootstrap` refuses to run without `--push`.
```sh
uv sync                                  # once: .venv from uv.lock
uv run k3d-ci install-k3d                # pinned, checksum-verified k3d -> ~/.local/bin
export GITHUB_TOKEN="$(gh auth token)"   # contents:write on this repo; never logged
uv run k3d-ci bootstrap --push           # cluster + mirror (state: hack/k3d/.state.json)
uv run k3d-ci validate                   # wait for sync + gate + smoke
uv run k3d-ci teardown                   # delete the cluster and the mirror branch
```
To inspect a mirror without publishing it:
`uv run k3d-ci build-mirror --cert <sealed-secrets-cert.pem> --keep-worktree`.
`validate` timings can be tuned with `APPEAR_TIMEOUT`, `HEALTH_TIMEOUT`,
`STABLE_POLLS` and `POLL_INTERVAL`. No `.env` file is ever read.

## Code layout (`hack/k3d/src/k3d_ci/`)

| Module | Responsibility |
|---|---|
| `cli.py` | the `k3d-ci` commands: wiring, error reporting, exit codes |
| `settings.py` | the environment, validated by pydantic-settings (token as `SecretStr`) |
| `config.py` | repo layout, pins (`HelmChart`, `K3dRelease`), `CiRef`, timings |
| `bootstrap.py`, `validate.py`, `smoke.py`, `teardown.py`, `installer.py` | one class per command |
| `mirror/` | `builder.py` (worktree, publish), `reseal.py` (mock secrets), `patches.py` |
| `github.py` | REST/GraphQL client: mirror ref and the GitHub-signed commit |
| `kube.py` | typed Kubernetes API access (official client), pinned to the k3d context |
| `tools/` | wrappers for `git`, `helm`, `k3d`, `kubectl`, `kubeseal` |
| `argocd.py`, `repository.py` | Application models; the app files root syncs |
| `process.py`, `console.py`, `yamlio.py`, `report.py`, `diagnostics.py` | process, logging, YAML, rendering |

## Development
```sh
uv run pytest && uv run ruff check hack/k3d && uv run ruff format --check hack/k3d && uv run pyright
```
The same checks run in the `python (k3d tooling)` job of `pr-validate`.
