# Access model — GitHub teams → roles, defined once

Everything that authenticates through **Dex** (GitHub connector) sees a user's GitHub team membership as the OIDC group
`<org>:<team-slug>` (e.g. `House-Operator:viewonly`). What each group may do is decided in **one file**:
[`access/access.yaml`](../access/access.yaml). A generator writes that mapping into each system's native config, and CI
fails if anyone edits a generated block by hand or forgets to regenerate.

| System | Where the mapping lands (generated) | Role values |
|---|---|---|
| Kubernetes (kubeconfig / kubectl) | `k8s/apps/auth/rbac/manifests/clusterrolebindings.yaml` (whole file) | ClusterRole: `cluster-admin`, `admin`, `edit`, `view` |
| Argo CD | `policy.csv` block in `k8s/infra/controllers/argocd/values.yaml` | `role:admin`, `role:readonly` |
| Vault | policies + external groups/aliases block in `k8s/apps/security/vault/manifests/configure-auth.yaml` | policy name (`admin`, or `access/vault-policies/<name>.hcl`) |
| Grafana | `role_attribute_path` in `k8s/infra/monitoring/kube-prometheus-stack/values.yaml` | `Admin`, `Editor`, `Viewer` (users in no listed team are rejected) |
| hass.lan tools (code-server, ESPHome, MQTT Explorer) | `allowedGroups` in `k8s/apps/auth/oauth2-proxy/values.yaml` | list of teams allowed through the front door (these tools have no read-only mode, so `viewonly` is not listed) |

A team that is **not** listed under a system has no access there.

| Team (GitHub slug) | Kubernetes | Argo CD | Vault | Grafana | hass.lan tools |
|---|---|---|---|---|---|
| `admins` | cluster-admin | role:admin | admin | Admin | allowed |
| `viewonly` | view (cannot read Secrets) | role:readonly | viewonly (no secret reads) | Viewer | — |

## Add a GitHub team

1. Create the team in GitHub (org → Teams). The **slug** is lowercase (team `ViewOnly` → `viewonly`); add its members (they must be org members).
2. Edit `access/access.yaml`: add the slug under `teams:` and a role under each `systems:` entry that should grant access.
   A new Vault policy needs a file `access/vault-policies/<name>.hcl` (no single quotes in it).
3. Regenerate and review the diff: `python3 -I hack/lint/access.py` (CI runs the same with `--check`).
4. Make Dex emit the group: `scripts/dex-config-edit.sh show` (how the GitHub connector selects teams) and, if teams are filtered,
   `scripts/dex-config-edit.sh ensure-team <slug>` — it re-seals `dex-config` (needs an admin kubeconfig; plaintext never touches disk).
5. Commit, merge, then `kubectl -n dex rollout restart deploy/dex` (Dex does not reload its config).
6. Vault only: the mapping is applied by the `configure-auth` hook, which runs on a **manual Sync** of the `vault` Application in Argo CD.
7. Members sign in again (new group claims are issued at login).

## Remove access / change a role

Edit `access/access.yaml` (delete the line or change the role), regenerate, merge. Vault: sync the `vault` app as above.

## Add a new SSO-protected tool

- Tool with native OIDC (like Argo CD, Grafana, Vault): add a static client with
  `scripts/dex-config-edit.sh add-client <id> <redirect-uri> <namespace> <secret-name> --out <file>`, then map groups in the tool's config.
- Tool without OIDC: add one entry to `services` in `k8s/apps/auth/oauth2-proxy/values.yaml` and a NetworkPolicy in the tool's chart
  (see that README). Who may use all such tools is `systems.hass-tools` in `access/access.yaml`.
