# CI / CD — infrastructure via GitHub Actions

Infrastructure (the Talos VMs) is managed by **OpenTofu driven from GitHub Actions**.
Applications are managed separately by **Argo CD** (see the architecture doc). No overlap:
Actions pushes infra on merge; Argo CD pulls apps continuously.

```
PR touching tofu/**  ──▶  tofu-validate (hosted)   fmt + validate, no lab access
PR touching infra    ──▶  tofu-plan (self-hosted)  real plan, commented on the PR
merge to main        ──▶  tofu-apply (self-hosted) apply, gated by the `prod` environment
```

## Workflows

| Workflow | Trigger | Runner | What it does |
|---|---|---|---|
| [tofu-validate](../.github/workflows/tofu-validate.yaml) | PR | GitHub-hosted | `tofu fmt -check` + `init -backend=false` + `validate` |
| [tofu-plan](../.github/workflows/tofu-plan.yaml) | PR (infra paths) | self-hosted | real `tofu plan` vs. Proxmox, upserts a PR comment |
| [tofu-apply](../.github/workflows/tofu-apply.yaml) | push to `main` / manual | self-hosted | `tofu apply -auto-approve`, behind the `prod` environment |

`tofu-plan` and `tofu-apply` share the `tofu-prod` concurrency group, so state operations
never run in parallel.

## Required GitHub configuration

Set these under **Settings → Secrets and variables → Actions**.

### Secrets
| Name | Value |
|---|---|
| `PROXMOX_API_TOKEN` | Full token string `tofu@pve!<id>=<uuid>` (the least-priv `tofu@pve` token from Phase 0) |
| `TF_STATE_PASSPHRASE` | Strong passphrase (≥16 chars) that encrypts the local state. **Back this up** — lose it and the state is unreadable |
| `PROXMOX_SSH_PRIVATE_KEY` | Private key whose public key is authorized on the PVE node; `bpg/proxmox` uses SSH for disk/image import |

### Variables
| Name | Value |
|---|---|
| `TF_STATE_DIR` | Absolute path to a **persistent** directory on the runner, e.g. `/opt/homelab/state` |

### Environment
Create an environment named **`prod`** and add yourself as a **required reviewer**.
Every `tofu-apply` run then pauses for a one-click approval before it touches the cluster.

## Self-hosted runner

The plan/apply jobs need to reach the Proxmox API (`10.10.6.5`, VLAN 6) and the Talos
nodes (`10.10.4.0/24`, VLAN 4), so they run on a self-hosted runner inside the lab.

**Recommended placement:** a small LXC on `hp`, on VLAN 6, labelled `self-hosted,homelab`.

Setup outline:
1. Create an unprivileged Debian LXC on `hp` (VLAN 6 IP, 2 vCPU / 2 GiB is plenty).
2. Install `git`, `curl`, `ca-certificates`, and [`mise`](https://mise.jdx.dev) (the workflows
   install the pinned OpenTofu/talosctl from `.mise.toml` via `jdx/mise-action`).
3. Create the persistent state dir: `mkdir -p /opt/homelab/state` (this is `TF_STATE_DIR`).
   Back it up (it holds the **encrypted** tfstate — Talos PKI + kubeconfig).
4. Generate an SSH keypair for the runner; add the **public** key to the PVE node's
   `authorized_keys`. Put the **private** key in the `PROXMOX_SSH_PRIVATE_KEY` secret.
5. Register the runner:
   **Settings → Actions → Runners → New self-hosted runner**, apply labels `self-hosted` and
   `homelab`, and install it as a service (`./svc.sh install && ./svc.sh start`).

> **Why self-hosted:** GitHub-hosted runners live on the public internet and cannot route to
> `10.10.x.x`. Only `tofu-validate` (which never connects) runs hosted.

## State

State is a **local** backend, **encrypted** with OpenTofu native state encryption
(`pbkdf2` + AES-GCM, passphrase from `TF_STATE_PASSPHRASE`). In CI it lives at
`$TF_STATE_DIR/prod.tfstate` on the runner's persistent volume; locally it defaults to
`tofu/clusters/prod/terraform.tfstate` (gitignored). The plaintext never hits disk or Git.

> **Follow-up:** when a cluster is up, consider migrating to a proper locking remote backend
> (e.g. an S3-compatible store / MinIO in-cluster) for multi-runner safety. Single runner +
> the `tofu-prod` concurrency group is sufficient for now.

## Renovate

Dependency bumps (providers, GitHub Actions pinned by SHA, mise tools) come via
[renovate.json5](../.github/renovate.json5). Enable it by installing the
**Mend Renovate GitHub App** on this repo (simplest), or run Renovate self-hosted on the
runner. `talosctl` major/minor bumps are intentionally disabled — the Talos version is
coupled to `talos_cluster.auto.tfvars` and must be bumped in both places together.

## Security notes
- **Vault trust is main-only.** The `github-actions` JWT roles bind `repository: House-Operator/HomeLab` **and** `ref: refs/heads/main` (`configure-auth.yaml`), so a workflow can only read secrets when it runs **from main** — any PR / feature-branch / other-repo run is refused. This applies to every current and future workflow on the `house-operator` role automatically. `house-operator-backup` additionally pins `job_workflow_ref` to `backup-cluster.yaml@refs/heads/main`.
  - Consequence: `tofu-plan` no longer runs on PRs (it used to hand the Proxmox token + PVE SSH key + state passphrase + R2 creds to PR branches). It's now manual (`workflow_dispatch`) from main; PR-time checks are `tofu-validate` (no secrets).
- **Signed-commit gate before Vault.** Every Vault-using workflow runs a step that calls `gh api .../commits/${{ github.sha }}` and aborts unless `commit.verification.verified == true` — so secrets are never fetched for an unverified commit. PR merges via the GitHub UI produce **GitHub-signed** merge commits (`verified`), so main's HEAD always passes; a direct unsigned push to main would be refused.
  - Recommended hardening (not auto-enabled — it changes merge ergonomics): add a **"require signed commits"** rule to the `default-branch` ruleset so unsigned commits can't reach main at all. With merge-commit PRs that pulls in unsigned PR commits, so pair it with **squash-merge** (one GitHub-signed commit) or sign your PR commits:
    ```sh
    # via the ruleset UI, or add a {"type":"required_signatures"} rule to the default-branch ruleset
    ```
- The repo is **private** and single-owner, so `pull_request` on a self-hosted runner is safe.
  If you ever add outside collaborators, set **Actions → Require approval for all external
  contributors** so their PRs can't run on the runner with secrets.
- The SSH key reaches the PVE node as a powerful user. To tighten, use a dedicated PVE OS user
  with scoped `sudo` for `qm`/`pvesm` and set `proxmox_ssh_username` accordingly.
