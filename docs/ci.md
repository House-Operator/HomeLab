# CI / CD — infrastructure via GitHub Actions

Infrastructure (the Talos VMs) is managed by **OpenTofu driven from GitHub Actions**.
Applications are managed separately by **Argo CD** (see the architecture doc). No overlap:
Actions pushes infra on merge; Argo CD pulls apps continuously.

```
PR (any change)      ──▶  pr-validate (hosted)     offline validation, required gate
PR (any change)      ──▶  security   (hosted)      Trivy/TruffleHog/dep-review + CodeQL default setup, required gate
PR / any branch       ──▶  tofu-plan  (self-hosted) real plan via house-operator-pr (owner-initiated, plan secrets only), advisory
manual dispatch      ──▶  tofu-apply (self-hosted) apply, gated by the `homelab` environment + house-operator-deploy role
merge (version bump) ──▶  cluster-upgrade (self-hosted) roll Talos + Kubernetes to the repo's versions, same environment gate
```

## Workflows

| Workflow | Trigger | Runner | What it does |
|---|---|---|---|
| [pr-validate](../.github/workflows/pr-validate.yaml) | PR | GitHub-hosted | **offline, no Vault** — tofu fmt/validate, kubeconform (strict, full-coverage), YAML syntax (PyYAML), actionlint, renovate-config, shellcheck (`scripts/`), **k8s conventions** (`hack/lint/conventions.py`, one directory per app — see `k8s/CONVENTIONS.md`), **python (k3d tooling)** (ruff, pyright strict, pytest via uv). Gate job **`pr-validate`** is a required check. |
| [k3d-validate](../.github/workflows/k3d-validate.yaml) | PR (same-repo) / merge queue / manual | GitHub-hosted | **offline, mocked credentials** — ephemeral k3d replica synced by ArgoCD from a GitHub-signed `ci/k3d/*` mirror branch; gates on every Application being Synced + Healthy (`uv run k3d-ci …`, see `hack/k3d/README.md`). Job **`k3d ArgoCD sync`** is a required check. |
| [security](../.github/workflows/security.yml) | PR / push `main` / weekly | GitHub-hosted | **offline, no Vault** — Trivy fs (vuln+secret gate, IaC-misconfig report, SARIF→code-scanning), TruffleHog (verified secrets), dependency-review (best-effort). Gate job **`security-scan`** is a required check. |
| [sync-cloudflare-lists](../.github/workflows/sync-cloudflare-lists.yaml) | daily / manual | self-hosted | rebuilds the Cloudflare IP list `trusted_sources` (UptimeRobot + GitHub hook addresses) from `ci/cloudflare-list-sources.yaml`; Vault role **`house-operator-cloudflare-lists`** (see [Cloudflare trusted-sources list](#cloudflare-trusted-sources-list)) |
| [tofu-plan](../.github/workflows/tofu-plan.yaml) | PR (infra paths) / manual (any branch) | self-hosted | real `tofu plan` vs. Proxmox via the **`house-operator-pr`** Vault role (owner `actor_id`, self-hosted runner, any branch, plan secrets only; signed-commit gated); **advisory** (not a required check — lab-dependent). |
| [tofu-apply](../.github/workflows/tofu-apply.yaml) | manual (`workflow_dispatch`) | self-hosted | `tofu apply -auto-approve`, behind the `homelab` environment (required reviewers); Vault role **`house-operator-deploy`** |
| [cluster-upgrade](../.github/workflows/cluster-upgrade.yaml) | push to `main` that changes `talos_version` / `kubernetes_version`, or manual (optionally read-only) | self-hosted | rolls the **live** cluster to the versions in the tfvars: Talos node by node, then Kubernetes (`house-operator cluster-upgrade`), then `tofu apply` to align the stored configs (see [Talos + Kubernetes upgrades](#talos--kubernetes-upgrades)); behind the `homelab` environment, role `house-operator-deploy` |

**CodeQL** runs via GitHub **default setup** (`languages: actions`, extended) — there is deliberately no CodeQL workflow in-repo (advanced + default setup conflict). `kubeconform` runs strict with **no** `-ignore-missing-schemas`; unresolved custom kinds fail — vendor their schema under `hack/crd-schemas/` (see `scripts/gen-crd-schemas.sh`).

`tofu-plan` and `tofu-apply` share the `tofu-prod` concurrency group, so state operations
never run in parallel. `cluster-upgrade` has its own group (a queued plan must not cancel a pending
upgrade) and refuses to start while a `tofu-apply` is running.

## Required GitHub configuration

Set these under **Settings → Secrets and variables → Actions**.

### Secrets
| Name | Value |
|---|---|
| `PROXMOX_API_TOKEN` | Full token string `tofu@pve!<id>=<uuid>` (the least-priv `tofu@pve` token from Phase 0) |
| `TF_STATE_PASSPHRASE` | Strong passphrase (≥16 chars) that encrypts the local state. **Back this up** — lose it and the state is unreadable |
| `PROXMOX_SSH_PRIVATE_KEY` | Private key whose public key is authorized on the PVE node; `bpg/proxmox` uses SSH for disk/image import |

### Variables
None. (`TF_STATE_DIR` is no longer a repository variable: both tofu workflows use a fresh
per-job directory, see [State](#state).)

### Environment
The **`homelab`** environment (Settings → Environments) has **required reviewers** (`admins`).
`tofu-apply` declares `environment: homelab`, so every run pauses for a one-click
approval before any step runs. Recommended: also set **Deployment branches → Selected branches →
`main`**.

The environment is also the **Vault trust boundary**: a job with `environment: homelab` gets an
`environment` claim in its OIDC token, and the Vault role **`house-operator-deploy`**
(`k8s/apps/security/vault/manifests/configure-auth.yaml`) is bound to `repository` + `ref=refs/heads/main` +
`environment=homelab` + `job_workflow_ref` = `tofu-apply.yaml@main`. A token
from any other workflow, branch, or a job without the environment cannot assume it. The
non-deploy main workflows (backup-apps, renovate, tofu-plan dispatch) keep the `house-operator` role.

## Self-hosted runner

The plan/apply jobs need to reach the Proxmox API (`10.10.6.5`, VLAN 6) and the Talos
nodes (`10.10.4.0/24`, VLAN 4), so they run on a self-hosted runner inside the lab.

**Recommended placement:** a small LXC on `hp`, on VLAN 6, labelled `self-hosted,homelab`.

**It is created and registered by the bootstrap tool** — nothing here is done by hand:

```sh
uv run --package homelab-bootstrap house-operator run secrets.yaml.gpg --phase runner      # see hack/bootstrap/README.md
```

The `runner` phase creates the unprivileged Debian LXC (nesting; one or more interfaces — each DHCP
or static, optional VLAN tag/firewall — as listed under `runner.nics` in the input file), installs
`git`, `curl`, `jq`, **Docker** (`renovatebot/github-action` and the image builds need it;
the `runner` user joins the `docker` group) and the actions runner (the release digest is verified), creates `/opt/homelab/state` (a leftover from earlier setups: CI no longer reads it, R2 is the source of state), registers the runner with the labels `self-hosted,homelab` through the
GitHub App (or a typed one-time token), installs it as a systemd service, and installs the
**root-owned job-started hook** (`scripts/runner-job-started-hook.sh` — required, the repo is
public; see *Security notes*). Every step checks first, so re-running changes nothing.

Verify: any job's **Set up runner** step shows `A job started hook has been configured by the
self-hosted runner administrator` and `runner job-started hook: allowed …`. The GitHub App needs
the organisation permission **Self-hosted runners: Read and write**; without it the tool asks for a
registration token instead (hidden prompt, never stored).

> **Why self-hosted:** GitHub-hosted runners live on the public internet and cannot route to
> `10.10.x.x`. Only `tofu-validate` (which never connects) runs hosted.

## State

State is a **local** backend, **encrypted** with OpenTofu native state encryption
(`pbkdf2` + AES-GCM, passphrase from `TF_STATE_PASSPHRASE`). **R2 (`prod.tfstate`) is the single
source of truth.** `tofu-plan` and `tofu-apply` always download it into a fresh per-job directory
(`$RUNNER_TEMP/tfstate`) and never reuse a copy left on the runner; the directory is removed at the
end of the job. The plaintext never hits disk or Git.

R2 has no locking for tofu, so [`state_store.py`](../hack/bootstrap/src/homelab_bootstrap/state_store.py)
adds it with S3 **conditional writes**, which R2 evaluates atomically (boto3, no shell). It is the only
implementation: `tofu-plan` and `tofu-apply` call `house-operator state pull|lock|push|unlock`
(uv-synced from `uv.lock`, like the backup workflows) and the bootstrap tool's `infrastructure` phase
uses the same class, so a manual run and a CI apply lock each other out.

**Coverage is enforced.** [`test_lock_coverage.py`](../hack/ci/tests/test_lock_coverage.py) fails CI
when a workflow job reads the state or acts on the lab (`state pull/push`, `cluster-upgrade`, `tofu
plan/apply`) without a `state lock` step before it and an `always()` `state unlock` after it. Today:
`tofu-plan`, `tofu-apply`, `cluster-upgrade` (not in read-only plan mode: it only inspects) and, inside
the tool, `backup-apps` / `backup-cluster` (`homelab-backup`) and every `house-operator run` and
`house-operator kubeconfig` on a laptop. Not covered because they are not part of the lock: the
repo-only workflows (validation, Renovate, automerge, enqueue, `/rebase`) and the hand-run shell
scripts under `scripts/` (`apply-apiserver-oidc.sh` changes Talos config: run it only when no
workflow is running).

The lock is **the** HomeLab operation lock, not only the state's: `tofu-apply`, `cluster-upgrade`
(not its read-only `plan`), `backup-apps`, `backup-cluster` and a whole `house-operator run` (not
`--plan`) all take it, so none of them overlaps another. A run that finds it held **waits up to
5 minutes** and then fails naming the holder (a run that long, e.g. a node upgrade, makes the
nightly backup fail once; the next night's run is unaffected). `cluster-upgrade` therefore needs no
`actions: read` to look for a running apply.

| Step | What it guarantees |
| --- | --- |
| `pull` | fresh copy of `prod.tfstate` plus its ETag as the baseline. If R2 cannot be read the job fails instead of continuing with an empty state; only a genuinely absent object (first run) starts empty |
| `lock` | exclusive lock object `prod.tfstate.lock` (`owner`, `created`), created with `If-None-Match: *` (exactly one creator wins) and read back. A second writer waits up to 5 min, then fails naming the holder. A lock older than 2 h is abandoned and replaced with `If-Match: <its etag>` (exactly one taker wins). `tofu-plan` only reads and takes no lock |
| `push` | requires the lock; uploads with `If-Match: <baseline etag>`, so R2 itself refuses (412) if anyone wrote in between. The job's state is then saved as `prod.tfstate.conflict-<time>` (nothing is lost, the other writer is not overwritten) and the job fails. The previous version is first copied to `state-backups/` (newest 20, only if it is still the version we pulled) and the upload is verified by downloading it again |
| `unlock` | releases the lock only if this job holds it; always runs |

`tofu-apply` runs `lock` → `pull` → apply → `push` → `unlock`. The push also runs after a failed or
partial apply (tofu writes state as it goes; dropping it would orphan what was already created), and
if the push itself fails the local copy is kept on the runner, since it is then the only one. If a
run dies hard and leaves the lock behind, delete `prod.tfstate.lock` in the bucket (or wait for the 2 h
expiry).

> **Follow-up:** when a cluster is up, consider migrating to a proper locking remote backend
> (e.g. an S3-compatible store / MinIO in-cluster) for multi-runner safety. Single runner +
> the `tofu-prod` concurrency group is sufficient for now.

## Argo CD push webhook

Argo CD polls Git every ~3 min; a GitHub **push webhook** makes a merge to `main` refresh the
tracking Applications immediately (they auto-sync, so the refresh starts the sync).

```
merge to main ──▶ GitHub push webhook ──▶ https://argocd.ogizhelev.com/api/webhook
                  (HMAC-SHA256 signed)     Cloudflare ─▶ tunnel ─▶ shared Gateway ─▶ argocd-server
```

- **Secret:** `argocd-secret` holds only a reference, `webhook.github.secret:
  $argocd-webhook-github:secret` (`k8s/infra/controllers/argocd/values.yaml`). The value lives in the
  `argocd-webhook-github` SealedSecret (`webhook-github.sealedsecret.yaml`, label
  `app.kubernetes.io/part-of: argocd` — required for `$`-references). Argo CD (v3.6.4) answers
  **400** `Webhook processing failed` to a GitHub payload whose signature doesn't match (not 401 —
  that path is only wired for registry webhooks), and Git payloads only ever trigger a *refresh* of
  apps it already tracks. With **no** secret configured it skips the check and answers 200.
- **Setup / rotation** — `scripts/setup-argocd-webhook.sh` (the secret only travels over stdin to
  `kubeseal` and the GitHub API; never printed, on argv, or on disk in plaintext):
  1. `scripts/setup-argocd-webhook.sh` — new secret → SealedSecret + repo webhook (push, JSON,
     TLS verified), left **inactive**.
  2. Commit the SealedSecret **in the same PR** as the `values.yaml` reference (never merge the
     reference alone: an unresolved `$`-reference falls back to the *literal string* — public in
     this repo — as the HMAC key). Merge; wait for the `argocd` app to be **Synced**.
  3. `scripts/setup-argocd-webhook.sh activate` — first sends a **badly signed probe**, which must
     get **400** (a 200 means Argo CD has *no* secret yet and verifies nothing → wait for the sync,
     re-run step 3); then activates the hook and has GitHub send a signed ping, which must get
     **200**. A **400** on the signed ping means the secrets differ: check the
     `argocd-webhook-github` Secret was unsealed and carries `app.kubernetes.io/part-of: argocd`
     (otherwise Argo uses the literal reference text as the key), then re-run step 3; re-run step 1
     (rotation) only if the SealedSecret it wrote was never merged. A **403** is Cloudflare, not Argo.
- **Cloudflare:** `/api/webhook` must stay reachable for GitHub. The zone's allow-list custom rule
  (block everything `not (…)` an allowed pattern) needs this clause, or GitHub gets Cloudflare's
  403 *Attention Required* page:
  ```
  or (http.host eq "argocd.ogizhelev.com" and http.request.uri.path eq "/api/webhook"
      and http.request.method eq "POST" and starts_with(http.user_agent, "GitHub-Hookshot/")
      and any(http.request.headers["x-github-event"][*] in {"push" "ping"})
      and ip.src in {<gh api meta --jq .hooks>})
  ```
  When the Cloudflare Access app for
  `argocd.ogizhelev.com` is added, also add a **more specific** Access app for
  `argocd.ogizhelev.com/api/webhook` with a **Bypass** policy whose include rule is the GitHub
  hook IP ranges (`gh api meta --jq .hooks`); the HMAC check is the authentication. If deliveries
  show 403 / a challenge page, check WAF / Bot Fight Mode for that path.
- **Troubleshooting:** repo Settings → Webhooks → *Recent Deliveries* (status + response), and
  `argocd-server` logs (`GitHub webhook HMAC verification failed` / `Webhook processing failed:
  HMAC verification failed` = wrong secret). Status: 200 ok · 400 bad signature (or bad payload) ·
  403 Cloudflare.

## Cloudflare trusted-sources list

The WAF custom rule lets UptimeRobot probes and GitHub's push webhook through by source address
(`ip.src in $trusted_sources`). The Free plan has ONE custom list (10,000 items), so every
publisher feeds that single list. [sync-cloudflare-lists](../.github/workflows/sync-cloudflare-lists.yaml)
rebuilds it daily (and on manual dispatch) with [`hack/ci/cloudflare_list_sync.py`](../hack/ci/cloudflare_list_sync.py).

- **Sources are data:** [`ci/cloudflare-list-sources.yaml`](../ci/cloudflare-list-sources.yaml) lists each
  publisher (`name`, https `url`, `format: lines|json`, `path` for json, `min_entries`). To trust another
  service add a source there; no code or rule change. Each entry's list comment is its source name.
- **Fails closed:** a source that is unreachable, malformed or below its `min_entries`, an address
  Cloudflare would refuse, more than 10,000 entries, or a result under half of the current list aborts
  the run with the list untouched. Nothing is written when nothing changed.
- **Credential:** the Cloudflare token (permission *Account Filter Lists: Edit* only) is Vault key
  `house-operator/data/cloudflare/tokens` → `update_list` (and `account_id`), read by the `house-operator-cloudflare-lists`
  role (policy `cloudflare-lists`), which only this workflow file on `main` can assume. After a change
  to that role (`configure-auth.yaml`) run a manual Sync of the `vault` Argo CD app.
- **One-time setup:** create the IP list `trusted_sources` in Cloudflare (Manage account → Configurations →
  Lists) and store its account ID as key `account_id` next to `update_list` (a token with only
  *Account Filter Lists* cannot list its accounts, so the script cannot discover the ID).

## `/rebase` — update a PR branch (on request, and automatically after every merge)

Comment `/rebase` on one of **your own** PRs (or run `update-branch` by hand with the PR number) and
[`update-branch.yaml`](../.github/workflows/update-branch.yaml) brings the branch up to date with
`main`. The comment is handled by [`rebase-command.yaml`](../.github/workflows/rebase-command.yaml) on a
GitHub-hosted runner (the self-hosted runner's hook refuses every PR comment) which only dispatches
`update-branch` (or `renovate` for a Renovate PR). [`hack/ci/update_branch.py`](../hack/ci/update_branch.py) merges `main` into the branch (the PR
is squash-merged, so history does not matter) and pushes a fast-forward as the GitHub App; the result
is a comment on the PR. Conflicts are resolved only by a `ConflictRule` (today: `uv.lock` is taken
from `main` and regenerated with `uv lock --no-build`, without the token). Any other conflicting file, or a failing rule, changes
**nothing** and the comment lists the files. Not done on purpose: Renovate PRs (a foreign commit makes
Renovate stop updating its branch: comment `/rebase` there and Renovate rebases it itself) and PRs from other authors.
Limits: the commits are unsigned (only `main` requires
signatures; the squash commit is signed by GitHub), pushes that touch `.github/workflows` need the
App's `workflows` permission, and a new commit makes CI run again.

**Automatic:** [`update-open-prs.yaml`](../.github/workflows/update-open-prs.yaml) runs after every push to `main`, waits 2 minutes
(a burst of merges becomes one round) and brings **every** open same-repo PR that is behind `main` up to date, except PRs already in the merge
queue (an update would remove them from it): your PRs and Dependabot's get `update-branch` (`auto=true`); a Renovate PR is rebased **by
Renovate** (the workflow ticks its "rebase/retry" box and starts `renovate.yaml` once), because a commit from anyone else makes Renovate stop
updating its branch. An approved Renovate PR is in the queue at once, so the rebase (a new commit) only hits PRs not approved yet. Before it reports a conflict, `update_branch.py` retries the
merge with the `histogram` and `patience` diff algorithms, which merge some blocks the default one cannot; a PR merged that way says so in the
commit message and the CI still has to pass. A real conflict still changes nothing: the PR gets **one** comment listing the files (not repeated
after the next merge while the text is the same); successful updates are silent.

**Labels** (created on first use, set by the automation, all best effort): `auto-merge` (auto-merge was requested for the PR; removed when it is
turned off: draft, `no-automerge`, new Renovate commit), `branch-updated` (main was merged into the branch by `update-branch`), `merge-conflict`
(the merge needs a human; removed after a later update, or by `update-open-prs` once the branch contains main) and `runs-cancelled`
(`cancel-on-close` cancelled runs of the closed PR).

**State labels on every open PR** ([`approval-labels.yaml`](../.github/workflows/approval-labels.yaml), run on PR events, queue enter/leave, every finished
`pr-validate` / `security` / `k3d-validate` / `tofu-plan` run, after each push to `main` and every 20 minutes): `queue/in-queue` or `queue/not-queued`
(is the PR in the merge queue) and one `failing/<check name>` per check that failed on the PR's head commit (e.g. `failing/k3d ArgoCD sync`; it goes away
when the check passes; cancelled and skipped runs do not count). Plus the approval labels:

**Approval labels** ([`approval-labels.yaml`](../.github/workflows/approval-labels.yaml), [`approval_labels.py`](../hack/ci/approval_labels.py);
on every PR push and review, after each push to `main` and every 20 minutes): a Renovate or Dependabot PR merges only after **you** approve its
head commit; an approval **survives a rebase or an update with main** (the PR still makes the same change: same files, same added/removed
lines, [`approval_carry.py`](../hack/ci/approval_carry.py)) and is void for anything else (another version, another file, a conflict fix,
a diff too big to compare). The ruleset has `dismiss_stale_reviews_on_push: false` so GitHub does not drop the approval on a push; the
check above is what keeps a changed PR from merging on an old approval (`automerge.yaml` revokes auto-merge, `enqueue.yaml` refuses).
The labels say what is going on:
`approval/required` (**action: review and approve**), `approval/granted` + `approved-by/<login>` (done, the latest commit is approved),
`approval/outdated` (**action: approve again**, the PR changed after your approval; a mere rebase does not count); your own PRs carry `approval/not-needed`.
A merged PR keeps its labels as the record. Dependabot's own runs have a read-only token, so its PRs are labelled by the scheduled sweep.

No step of that workflow is inline shell: the signature gate
([`signed_commit.py`](../hack/ci/signed_commit.py)), the PR eligibility check
([`pr_gate.py`](../hack/ci/pr_gate.py)), the merge and the result comment
([`pr_report.py`](../hack/ci/pr_report.py)) are stdlib Python classes with tests. Security rules they
share: inputs are validated before use (PR number, branch, commit id, `github.com` URL); the token is
only in an `Authorization` header or git's env config (never argv or a URL), is never printed (the
sanitizer also removes it and its base64 form from anything shown), redirects are not followed, children get an allow-listed environment, and file names,
git output and earlier step outputs are sanitised (control characters, `::` workflow commands,
markdown/@mentions, length) before they reach a log, an output or a comment.

## Renovate

**One owner per dependency** (no duplicate PRs): Dependabot bumps the SHA-pinned GitHub Actions (Renovate's App has no `workflows`
permission, deliberately), Renovate everything else — charts, images, providers, mise tools, `uv.lock`, Talos/Kubernetes and the k3d CI
chart pins. The CI linters (`kubeconform`, `actionlint`, `trivy`) are mise tools in `.mise.toml` with checksums in `mise.lock`; they used to be
unverified `curl | tar` downloads with no version tracking. Dependabot waits 3 days (`cooldown`) before it proposes a new action release.
Not tracked by any bot: the k3d binary version in `hack/k3d/src/k3d_ci/config.py` (its SHA-256 digests must be updated together, by hand) and
the `uv` version range in `pyproject.toml`. Bot PRs never merge by themselves: Renovate PRs need your approval of the exact commit
(then the merge queue merges them), Dependabot PRs you merge by hand.

Dependency bumps (providers, GitHub Actions pinned by SHA, mise tools) come via
[renovate.json5](../.github/renovate.json5). Enable it by installing the
**Mend Renovate GitHub App** on this repo (simplest), or run Renovate self-hosted on the
runner.

**Talos and Kubernetes versions** live in `tofu/clusters/prod/talos_cluster.auto.tfvars`
(`talos_version`, `kubernetes_version`, each found via a `# renovate:` comment). `talosctl` in
`.mise.toml` and `talos_version` are one Renovate group, so they can never drift apart:

| PR | Contains | Notes |
|---|---|---|
| `talos` | patch of `talos_version` + `talosctl` | label `cluster-upgrade` |
| `talos-minor` | minor of both | own PR, label `cluster-upgrade` |
| `kubernetes` / `kubernetes-minor` | patch / minor of `kubernetes_version` | label `cluster-upgrade`; capped at `<1.38.0` (what Talos 1.14 supports), raise the cap with the Talos minor |

Majors are never proposed. Renovate PRs only merge after your approval (see Auto-merge), so reading
the PR and approving it is the decision to upgrade.

### Talos + Kubernetes upgrades

Merging a bump does not touch the nodes by itself; it starts
[cluster-upgrade](../.github/workflows/cluster-upgrade.yaml) (only when a version *line* changed: a
comment edit is ignored), which waits for approval of the `homelab` environment like `tofu-apply`.
Then `house-operator cluster-upgrade` (hack/bootstrap/src/homelab_bootstrap/cluster_upgrade.py):

1. reads the wanted versions from the tfvars and the **live** cluster from Talos itself
   (`talosctl get members`): every node, its role and the Talos version it runs. There is no node
   list to maintain: a worker you add later is discovered and, if it is behind, upgraded;
2. refuses to start if the cluster is not healthy (`talosctl health`), never downgrades, and never
   skips a minor version (one minor at a time, set the intermediate version first);
3. upgrades every node that is behind, **control plane first, one node at a time**:
   `talosctl upgrade --image <that node's own installer image at the new version> --drain`, then
   waits until the node is back on the new version and the cluster is healthy again. The image is
   taken from the node's live `UnattendedInstallConfig`, so each node keeps its schematic (the NVIDIA
   image for the GPU worker, the base image for the rest) and its system extensions;
4. then, if Kubernetes is behind (API server or any kubelet), `talosctl upgrade-k8s --to <version>`.

It is idempotent: with nothing to do it changes nothing, and re-running after a failure continues
where it stopped. With a single control plane the Kubernetes API is down while that node reboots.
Run it read-only first with *Run workflow → plan* (shows the node list, versions, and the
`upgrade-k8s --dry-run` plan). It needs the Vault role `house-operator-deploy` to include this
workflow (`configure-auth.yaml`), the cluster's talosconfig/kubeconfig come from the tofu state in R2
and are deleted at the end of the job.

5. **in the same run**, once the nodes run the new versions: `tofu apply` (the same apply as
   tofu-apply, with the Proxmox credentials from Vault), which only aligns the stored machine configs
   (installer image, component versions, DNS, kubeconfig) with what is now running, no node is
   rebooted. The state goes back to R2 (`state push`, If-Match) and the lock is released afterwards.
   *Run workflow → plan* runs `tofu plan` instead and pushes nothing. If the upgrade fails, the apply
   does not run. One `homelab` approval covers both parts; tofu-apply stays for manual infra changes.

A node created by tofu (a new worker) is installed at the repo's `talos_version` from the start.

Renovate runs **self-hosted** ([renovate.yaml](../.github/workflows/renovate.yaml), every 6h +
manual dispatch, one run at a time) as the GitHub App `houseoperatorapp[bot]`.

**What it tracks (k8s):** every unit in `k8s/<apps|infra>/<category>/<unit>/` (see
[`k8s/CONVENTIONS.md`](../k8s/CONVENTIONS.md)):
- `argocd` manager: chart versions (Helm repo + OCI) and git chart tags in `application*.yaml`.
- `kubernetes` manager: `image:` lines in `manifests*/` — `tag@sha256`, digests pinned + refreshed.
- regex managers F1–F3: `# renovate:` comments in `values*.yaml` (formats documented in
  `renovate.json5`; `helm-values` is off to avoid double tracking).

**One PR per unit** (`renovate/<unit>`): a chart bump and all of that unit's image bumps land
together, **including digest-only refreshes** (a dependency that has a new version AND a new digest on
its current tag gets just the version bump). You approve → auto-merge + the merge queue (see *Auto-merge*).
Every Renovate PR is labelled with what it holds: `dependencies` plus the update type (`major` / `minor` /
`patch` / `digest` / `lockfile`) and the kind (`docker` / `helm` / `opentofu` / `mise`); Talos and
Kubernetes PRs also carry `cluster-upgrade`.

**What a digest bump contains:** a digest-only PR keeps the tag (`5.3.1`) and only changes the
`@sha256:`, so the diff shows no version. [digest-notes](../.github/workflows/digest-notes.yaml)
([`hack/ci/digest_notes.py`](../hack/ci/digest_notes.py)) comments on every Renovate PR that changes
an image pin with a table of old → new, read from the registry labels
(`org.opencontainers.image.version`, build date, revision), e.g. `5.3.1_v2.1.3-ls493 → 5.3.1_v2.1.3-ls494`,
plus a compare link when the image publishes its source. The comment is edited in place on each push.
It is read-only (`contents: read`; only the comment needs `pull-requests: write`).

**Own apps** (`lpr-management`, `bulsatcom`): GHCR is private and a GitHub App token can't read
packages, so versions and image digests come from the apps' **GitHub Releases** (custom
datasource `house-operator-release`, which parses `pull by digest:` from the release body). The
workflow mints a **second, read-only App token** (`FrigateLPRManagement.v2,bulsatcom-k8s`,
`contents:read` + `metadata:read`) and hands it to Renovate only, via host rules scoped to those
repos' URL prefixes. No PAT, no new secret — the App key stays in Vault
(`house-operator/data/github-app`).

**Dry run / debugging:** *Actions → Renovate → Run workflow* with `dry_run=lookup|full` (no
branches/PRs written) and `log_level=debug`.

## Auto-merge

[automerge.yaml](../.github/workflows/automerge.yaml) (hosted, `GITHUB_TOKEN` only, triggered by `pull_request` — `pull_request_target`
is blocked by default in public repos and isn't needed; no job checks out PR code) decides **when** a
PR may merge and hands the enqueue to [enqueue.yaml](../.github/workflows/enqueue.yaml)
(`workflow_dispatch` on **main**, self-hosted, Vault role `house-operator` → GitHub App token scoped to
HomeLab with `contents`+`pull-requests: write`). It re-checks the PR itself (inputs are untrusted:
owner PR without `no-automerge`, or Renovate PR whose head the owner approved) and turns on GitHub
**native auto-merge (squash)** as the App — a PR still merges only once **every ruleset-required check
is green**. Requires repo setting **Allow auto-merge** (on).

[cancel-on-close.yaml](../.github/workflows/cancel-on-close.yaml) stops every run that is still running or queued for a PR the moment it is closed or merged (and labels the PR `runs-cancelled`) (also an admin-bypass merge): the PR's own runs and those of its merge-queue entry (`gh-readonly-queue/main/pr-<N>-*`). `pr-validate` and `security` also cancel their superseded `pull_request` runs when a PR gets a new push (like `k3d-validate`); merge-queue, push and scheduled runs never cancel each other.

> **Why the App token:** GitHub's built-in `GITHUB_TOKEN` *cannot add PRs to a merge queue* (GitHub
> docs, "automate Dependabot with Actions"). Auto-merge enabled with it is recorded
> (`enabled by github-actions`) but the PR never enters the queue, and events it causes wouldn't start
> the `merge_group` checks either. Manual fallback: **Merge when ready** in the UI, or
> `gh pr merge <n> --squash --auto` as yourself.

| Job | Trigger | What it does |
|---|---|---|
| `owner-automerge` | **your** PR into `main` is opened (non-draft) or marked *Ready for review* | dispatches `enqueue.yaml` (auto-merge as the App). **Opt out:** open as a draft, or add the **`no-automerge`** label (disables it; removing the label re-enables). Converting back to draft disables it. |
| `owner-requeue` | the merge queue **removes your PR** (its `merge_group` checks failed or timed out, e.g. a flaky k3d run) | enqueues it again, at most **twice per head commit** (tracked by a hidden `<!-- requeue:<sha> -->` comment; labelled `queue-retry`), then leaves it for you. Draft / `no-automerge` PRs are skipped. A new push resets the budget. |
| `renovate-approved` | **you approve** a Renovate PR (`renovate/*` → `main`) | dispatches `enqueue.yaml` for the approved commit (`--match-head-commit`). Other reviewers / PRs: no-op. |
| `renovate-new-commit` | a **new commit** lands on a Renovate PR (new version, rebase, lockfile refresh) | turns auto-merge **off** unless you approved that exact head — so only a commit you approved merges. Re-approve to re-queue. |
| `renovate-rerun` | **you tick** the *rebase/retry* box on a Renovate PR | dispatches `renovate.yaml` on `main` immediately instead of waiting for the schedule. **Not for a conflicting PR**: GitHub runs no `pull_request` workflow for a PR with a merge conflict, so the tick does nothing there; comment `/rebase` instead ([rebase-command.yaml](../.github/workflows/rebase-command.yaml), also hosted, works with conflicts). |

**Merge queue — no more *Update branch*.** `main` requires a **merge queue** (ruleset rule
`merge_queue`: squash, `ALLGREEN`, ≤5 PRs per group, 60 min check timeout). When a PR's checks pass,
auto-merge puts it in the queue; GitHub builds a temporary `gh-readonly-queue/main/…` commit =
current `main` + the PRs ahead of it + this PR, runs the required checks on **that** commit
(`merge_group` trigger in `pr-validate`, `security`, `k3d-validate`), and squash-merges in order.
So with PR1, PR2, PR3 queued: PR1 merges, PR2 and PR3 are already being tested on top of it — nobody
updates or rebases anything. *Strict up-to-date* is **off** (the queue supersedes it).

Renovate's own `automerge` stays **off** (your approval is the gate) and `rebaseWhen: conflicted`:
a Renovate PR that is merely behind is not rebased (the queue handles it); only a real conflict
rebases it, and that new commit needs your re-approval. On **your own** PRs, commits you push after
auto-merge is enabled keep it on; on **Renovate** PRs they revoke it and leave the queue
(`renovate-new-commit`). Opting out (draft / `no-automerge`) also removes a PR from the queue.
Merges are made by the queue on behalf of the App, so the `push` to `main` fires `security`'s push
run (the only `push: main` workflow); the queue already ran every required check on the exact commit
that lands.

## Security notes
- **Vault trust boundaries** (`k8s/apps/security/vault/manifests/configure-auth.yaml`, JWT mount `github-actions`):
  | Role | Who can assume it | Secrets |
  |---|---|---|
  | `house-operator-deploy` | `tofu-apply` / `cluster-upgrade`, **main**, `environment: homelab` (required reviewers) | all CI KV (`house-operator-ci`) |
  | `house-operator` | any workflow running **from main** (backup-apps, renovate, enqueue) | all CI KV (`house-operator-ci`) |
  | `house-operator-backup` | `backup-cluster.yaml` from main (until the Python tool replaces it) | CI KV + raft snapshot |
  | `house-operator-backup-cluster` | `backup-cluster.yaml` from main | restic + R2 + `talos-backup` + the `sealed-secrets-key*` KV entries + raft snapshot; no Kubernetes access |
  | `house-operator-backup-apps` | `backup-apps.yaml` from main | restic + R2 only; no Kubernetes access (Zigbee2MQTT is backed up through its own API) |
  | `house-operator-pr` | any run **initiated by the owner** (`actor_id`) on the self-hosted runner — **any branch, any event** (PRs, feature-branch or main dispatch) | **plan secrets only** (`house-operator-plan`: `proxmox/*`, `tofu`, `r2`) |
  The high-value secrets (GitHub App key, restic) are reachable **only from main**; feature-branch work gets plan secrets without merging. **Renovate PRs get no lab secrets** (the former `house-operator-renovate` role was removed: a `renovate/*` PR runs unreviewed content — a poisoned action, provider or tool, or a rewritten workflow — before the owner has seen it). To plan one, run `tofu-plan` by hand on its branch (Actions → tofu-plan → Run workflow → `renovate/…`): the actor is then the owner.
  - Consequence: `pr-validate` + `security` stay **offline** (no Vault). `tofu-plan` always uses `house-operator-pr`, even from main (least privilege — it only needs plan secrets).
- **Owner plan access (`house-operator-pr`).** Bound to `{repository, actor_id=<owner>, runner_environment=self-hosted}` — no branch/event restriction, so you can plan from any branch. Bots and other users have different `actor_id`s and never match; fork-PR jobs are refused by the runner hook. **Accepted risk:** anyone who can act as the owner on GitHub (stolen PAT/session) can read the *plan* secrets from a branch — mitigated by org 2FA and the narrow policy. Vault can't see signatures; the workflow's signed-commit gate runs before `vault-action`.
- **Backups use no Kubernetes credential (`hack/backup`).** `backup-apps` / `backup-cluster` run `homelab-backup`, which logs in with the job's OIDC token to dedicated, narrow roles (`house-operator-backup-apps`, `house-operator-backup-cluster`). `backup-apps` asks Zigbee2MQTT for its own backup over the frontend websocket (`ws://zigbee2mqtt.lan/api`, `bridge/request/backup`). `backup-cluster` reads the sealed-secrets keys from KV (`k8s-secrets/kube-system/sealed-secrets-key*`; copied there by hand after each 30-day key rotation, the job warns when the newest one is older than 35 days), fetches the Vault raft snapshot over `GET /v1/sys/storage/raft/snapshot`, and takes the etcd snapshot with a Talos client cert limited to `os:etcd:backup` (KV `house-operator/talos-backup`, rotate yearly).
- **Vault is reached over HTTPS (`https://vault.lan`, internal CA).** The certificate comes from the cluster's `internal-ca`; its PUBLIC certificate is committed as `ci/internal-ca.crt`. `hashicorp/vault-action` is a Node action and ignores the OS trust store, so each of those steps sets `NODE_EXTRA_CA_CERTS: ${{ github.workspace }}/ci/internal-ca.crt` (needs the checkout first). `hack/backup` (Vault + the Zigbee2MQTT `wss://` socket) trusts the same file on top of the system roots (`homelab_bootstrap.tls`, override with `HOMELAB_INTERNAL_CA`); the `vault` CLI in `scripts/dr-bundle.sh` gets `VAULT_CACERT`. No change on the runner itself is needed. If the CA is ever re-issued, replace `ci/internal-ca.crt` in the same PR.
- **Signed-commit gate before Vault.** Every Vault-using workflow aborts unless `commit.verification.verified == true` before `vault-action`. On `pull_request` it checks `github.event.pull_request.head.sha` (the author's commit), not `github.sha` (the ephemeral merge commit) — so an unsigned PR commit fetches no secrets. Vault itself cannot see signatures (no OIDC claim); this gate is the enforcement. PR merges via the GitHub UI produce **GitHub-signed** squash commits (`verified`), so main's HEAD always passes.
- **Actions allow-list and deploy branch (repo settings, not in Git).** Only GitHub-owned actions and the 7 third-party ones in use (`astral-sh/setup-uv`, `fpicalausa/remove-stale-branches`, `hashicorp/vault-action`, `jdx/mise-action`, `renovatebot/github-action`, `trufflesecurity/trufflehog`, `webfactory/ssh-agent`) may run, and every `uses:` must be pinned to a commit SHA. A workflow that uses a new third-party action fails until it is added: Settings → Actions → General → *Allow select actions* (or `gh api -X PUT repos/House-Operator/HomeLab/actions/permissions/selected-actions`). The `homelab` environment (reviewers: the `admins` team) only accepts deployments from `main`.
- **Required signed commits + status checks (repo ruleset).** `default-branch-hardening` (`.github/rulesets/default-branch-hardening.json`, repo ruleset id `28878267`) enforces `required_signatures`, PR-only + squash + linear history, no force-push/deletion, a **merge queue** (see *Auto-merge*), and **11 required status checks**: the aggregates `pr-validate` + `security-scan`, the individual jobs (`actionlint (workflows)`, `kubeconform (k8s manifests)`, `yaml syntax`, `renovate config`, `shellcheck (scripts)`, `tofu fmt + validate`, `Trivy (deps, secrets, IaC misconfig)`, `TruffleHog (git-history secrets)`) and the k3d deploy gate `k3d ArgoCD sync` (see `hack/k3d/README.md`) — all of them also run on every merge-queue commit (`merge_group`). **CodeQL** is enforced by the `code_scanning` rule (CodeQL + Trivy results, medium+, on the PR), **not** as required status checks: CodeQL *default setup* never runs on `merge_group`, so requiring its `CodeQL` / `Analyze (actions)` contexts would make every queue entry time out. (To also scan queue commits, move CodeQL to advanced setup with a `merge_group` trigger.) `tofu-plan` is deliberately **not** required (path-filtered + self-hosted, so it doesn't report on every PR). PRs need **0 approvals** (single maintainer — self-approval is impossible) but must pass every required check; each check is pinned to its producing app (`integration_id` 15368 = GitHub Actions) so another app can't spoof a context. The `House-Operator/admins` team's bypass is **`pull_request` mode**: it can only be used to merge a PR, never to push to `main` directly — use it deliberately, it skips required checks. Keep the JSON in sync with the live ruleset: export it with `gh api repos/House-Operator/HomeLab/rulesets/28878267` after any UI change. Kept at the **repo** level, not org-wide: an org ruleset required-check would block PRs in every repo lacking that workflow (and org rulesets need GitHub Team anyway — the org is Free).
- **The repo is PUBLIC and the runner is persistent on the LAN** — a fork PR that runs on it can backdoor the host and later steal secrets from main-branch jobs. On `pull_request` GitHub runs the workflow file **from the PR**, so `if:` guards in this repo (tofu-plan has one) are defense-in-depth only. The enforced controls are:
  1. **Never approve workflow runs for fork PRs** (repo setting: require approval for all external contributors — on).
  2. **Runner-side job-started hook** — `scripts/runner-job-started-hook.sh` refuses fork PRs (and PR comments) before any step runs; a PR cannot remove it. **Installed on `gh-runner` (2026-12-07)** and proven live: a denied job fails at *Set up runner* with every workflow step (checkout, Vault, …) skipped. Install (also setup step 6 above):
     ```sh
     sudo install -o root -g root -m 0755 scripts/runner-job-started-hook.sh /opt/actions-runner-hooks/job-started.sh
     echo 'ACTIONS_RUNNER_HOOK_JOB_STARTED=/opt/actions-runner-hooks/job-started.sh' >> <runner-dir>/.env
     cd <runner-dir> && sudo ./svc.sh stop && sudo ./svc.sh start
     ```
     Optional `HOOK_ALLOWED_REPOS=owner/repo,...` in the same `.env` restricts which repos may use the runner.
     A second, **job-completed hook** (`scripts/runner-job-completed-hook.sh`, `ACTIONS_RUNNER_HOOK_JOB_COMPLETED`, installed the same way by the bootstrap `runner` phase) runs after every job — also an OOM-killed one — and reclaims what it left: Renovate's container `/tmp` (`runner.temp/renovate-tmp`, plus the old tmpfs `/tmp/containerbase` and `/tmp/renovate`) and dangling Docker images. The runner LXC has 2 GB RAM and its `/tmp` is a tmpfs, so leftovers there are memory. Best effort; it never fails a job.
  3. Longer term: ephemeral runners and a dedicated runner group per repo (see the security remediation plan).
- The SSH key reaches the PVE node as a powerful user. To tighten, use a dedicated PVE OS user
  with scoped `sudo` for `qm`/`pvesm` and set `proxmox_ssh_username` accordingly.
