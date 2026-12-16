# Auth stack audit and the authentik migration

Scope: everything between a human and a privileged system — the SSO (formerly Dex + oauth2-proxy, now authentik), the
OIDC consumers (kube-apiserver, Argo CD, Vault, Grafana), the proxied tools (code-server, ESPHome, MQTT Explorer),
and the secrets and break-glass paths around them. Status legend: **Fixed** = changed by the authentik PR,
**Listed** = real, deliberately not changed here (own PR / owner decision).

## What changed, in one picture

```
GitHub org teams ──(OAuth source + team mapping)──► authentik  auth.ogizhelev.com  (2 server + 2 worker, CNPG 3 instances)
                                                      ├─ OIDC: kubernetes (public client, PKCE) · argocd · vault · grafana
                                                      └─ proxy outpost (embedded): code|esphome|mqtt.hass.lan ─► backends
Sign-in: GitHub only (the login page redirects straight to GitHub; passkey login was dropped by decision)
Groups: House-Operator:<slug>  — unchanged, so k8s RBAC / Argo policy.csv / Grafana role path / Vault aliases are untouched
```

All authentik configuration is blueprints in Git; the team→app bindings and the tool list are **generated** from
`access/access.yaml` (`python3 -I hack/lint/access.py`, `--check` in CI). A wiped database converges back to the same
configuration; what it cannot restore is users and sessions (see *Backups*).

## Findings

### Fixed in this PR

| # | Severity | Finding | Fix |
|---|---|---|---|
| F1 | High | Dex configuration (clients, GitHub connector, secrets) existed **only** as one sealed blob: invisible in review, unrestorable piecemeal, and a config change never rolled the pod. Argo `selfHeal` reverts `kubectl rollout restart`, which is how a stale pod kept serving `Invalid client_id`. | Config as blueprints in Git; authentik re-applies them by itself; no restart needed. |
| F2 | High | The Argo CD **admin password bcrypt hash was committed in the public repo** (`argocdServerAdminPassword`). Offline-crackable by anyone. | Removed. Break-glass is `argocd login --core` (uses the kubeconfig, no password). **If that password is used anywhere else, change it.** The old value is still in git history. |
| F3 | High | Authorisation was decided only inside each app. Vault's OIDC role handed a token (policy `default`) to **any** user with a valid login; nothing at the SSO stopped a user from launching an app their team is not listed for. | authentik application bindings: only the groups listed for a system in `access.yaml` can launch that application. Non-org-members are refused at the source. |
| F4 | High | Vault revoked nothing: removing a team from `access.yaml` left its `github-<team>` identity group (and policy attachment) in Vault forever. | The generated `configure-auth` block now deletes `github-*` identity groups that are no longer listed. |
| F5 | Medium | kubelogin used a **confidential** Dex client: its secret sat in plaintext in every user's kubeconfig. | Public client with PKCE (`--oidc-pkce-method=S256`); `scripts/setup-oidc-kubeconfig.sh` no longer handles a secret. |
| F6 | Medium | Client secrets were duplicated by hand (Dex blob + each consumer Secret): rotate one side and SSO breaks. | `scripts/authentik-secrets.py` generates and seals every value once into all places; a test checks the `!Env` keys, the script's keys and the consumers agree. |
| F7 | Low | oauth2-proxy ran a single replica, so one pod gated all three tools (Dex already had 2 replicas, anti-affinity and a PDB). | authentik: 2 server + 2 worker, PDBs, soft topology spread, DB with 3 instances, ServiceMonitor for metrics; the proxy is part of the server pods. |
| F8 | Medium | oauth2-proxy front door served all tools from `hass.lan/<path>`; Home Assistant's service worker on that origin captured `/code` (the "/code opens Home Assistant" bug), and path-prefix proxying is fragile. | One host per tool (`code|esphome|mqtt.hass.lan`) — separate origins, the clash disappears. |
| F9 | Medium | Tool NetworkPolicies trusted the oauth2-proxy namespace; any pod there could bypass the login. | They now admit only pods labelled `app.kubernetes.io/name=authentik` + `component=server` in namespace `authentik`. |
| F10 | Low | Dead sealed secrets (`dex-client`, `oidc-dex`, `clients`, …) and docs that described Dex flows (`dex-config-edit.sh`) and said the repo was private. | Removed; docs rewritten (`access.md`, `architecture.md`, `ci.md`, `disaster-recovery.md`). |
| F11 | Low | No phishing-resistant sign-in. | Decision: sign-in is GitHub-only (auto-redirect), so GitHub's own 2FA/passkeys are the factor; authentik-side passkey login was built, then dropped. The passkey objects stay in the blueprint, unreachable, and can be re-enabled (see `blueprint-flows`). |

### Listed only (not changed here)

| # | Severity | Finding | Suggested next step |
|---|---|---|---|
| L1 | High | **No backups of the authentik database** (no CNPG `ScheduledBackup`/barman). Losing both DB instances loses users and sessions; config reconverges from Git. | Follow-up PR: barman object store to R2 + `ScheduledBackup`, mirroring how other data is backed up (`docs/disaster-recovery.md`). Until then rely on the break-glass paths below. |
| L2 | High | Vault's listener has `tls_disable = 1` (plain HTTP in-cluster, including the raft `leader_api_addr`), and its init material (root token, unseal keys) is kept in the `vault-init` Secret (`docs/disaster-recovery.md`). | TLS on the Vault listener; move unseal to auto-unseal/transit. |
| L3 | Medium | Single control-plane node: API server down = no kubectl (SSO or not). | Third-party decision (hardware); at least keep the admin kubeconfig and Talos config backed up. |
| L4 | Medium | No default-deny NetworkPolicy / CiliumNetworkPolicy baseline; the authentik DB has no NetworkPolicy (CNPG operator + replication need an explicit allow-list). | Namespace baseline + a policy for `authentik-db`. |
| L5 | Medium | Gateway `allowedRoutes` is `All` namespaces: any namespace may attach a route to the shared Gateway (and claim a hostname). | Restrict to a label selector. |
| L6 | Medium | In-cluster SSO depends on Cloudflare: Argo/Grafana/Vault resolve `auth.ogizhelev.com` through the public tunnel. A Cloudflare or WAN outage breaks SSO logins to local services. | CoreDNS rewrite to the Gateway's internal address. |
| L7 | Low | Home Assistant `/config` is not actually in `backup-apps`. | Add it. |
| L8 | Low | `hack/lint` is excluded from ruff/pyright. | Include it. |
| L9 | Low | Secrets files and kubeconfigs on a OneDrive-synced folder. | Move off cloud sync. |
| L10 | Low | docs claim PSA `restricted` as default; the cluster default is `baseline` (some namespaces privileged). | Align docs or tighten. |

## Availability

- authentik server ×2, worker ×2 (both keep running through one node loss, `maxUnavailable: 1` PDBs); sessions and
  outpost state are in PostgreSQL, so any server replica can serve any request. The embedded outpost runs in the server pods.
- CNPG `authentik-db`: 3 instances, hard topology spread (2 + 1 over the two workers), automatic failover (`authentik-db-rw`).
- `AUTHENTIK_BOOTSTRAP_*` is read only at the first start against an empty database; changing the Secret later changes nothing.
- While authentik is down: **no new** SSO logins (Argo UI, Grafana, Vault OIDC, kubectl once the access token (1 h) expires,
  tools behind the proxy). Break-glass below keeps the cluster operable.
- Resources are small (512 Mi requests, 1 Gi limit per pod, ×4 + DB): watch memory on the two workers.

## Readability

- One source of truth for who-gets-what (`access/access.yaml`); every consumer's native config carries a generated, marked block.
- One unit (`k8s/apps/auth/authentik`) and a README; no config in the UI.
- Blueprints are split by concern: GitHub source, sign-in flow, apps, access (generated), tools (generated).
- `hack/lint/tests/test_authentik_blueprints.py` validates every blueprint against a vendored subset of authentik's schema,
  references, `!Env` keys and bindings, so a typo fails in CI instead of at 2 a.m.

## Break-glass runbook

authentik is a single point of login. These paths do **not** depend on it:

| System | Path |
|---|---|
| Kubernetes | Admin client-certificate kubeconfig (from `talosctl kubeconfig`, Talos config at `~/.talos/config`). It does not go through OIDC. Keep it. |
| Argo CD | `argocd login --core` (talks to the cluster API with your kubeconfig); or `kubectl -n argocd port-forward svc/argocd-server 8080:80` with a temporary admin password only if you re-enable the admin account. |
| Vault | Root token / unseal keys from the `vault-init` Secret (see `docs/disaster-recovery.md`); `vault login` with a token. |
| Grafana | The local admin account (`grafana admin` secret); OAuth login stays enabled alongside it. |
| authentik itself | (1) GitHub login (the login page redirects straight to GitHub). (2) Stock flow with the bootstrap `akadmin` password: `https://auth.ogizhelev.com/if/flow/default-authentication-flow/`. (3) Recovery link: `kubectl -n authentik exec deploy/authentik-server -- ak create_recovery_key 10 akadmin` → open `/recovery/use-token/<key>/`. (4) Reset the password: `kubectl -n authentik exec -it deploy/authentik-server -- ak changepassword akadmin`. |

## Rollout checklist (owner)

The PR is a **draft**: it carries `SEALED-PLACEHOLDER` secrets and CI refuses to merge it until they are sealed.

1. **GitHub OAuth app**: create one for authentik with callback
   `https://auth.ogizhelev.com/source/oauth/callback/github/` (WITH the trailing slash: authentik sends it literally and GitHub rejects a mismatch); approve the app for the org (the team mapping reads
   `/user/teams`, scope `read:org`).
2. `scripts/authentik-secrets.py --admin-email <you>` — seals all four secret files in one run.
   Commit them (signed), push, mark the PR ready, merge.
3. Argo deploys `authentik-db` (wave 1), then `authentik` (wave 2). Check `kubectl -n authentik get pods`, then sign in
   as a GitHub user and verify your `groups` claim.
4. Verify per consumer: Argo CD login → Grafana → Vault (**manual Sync** of the `vault` app first, it re-runs `configure-auth`)
   → `https://code.hass.lan/`, `esphome.hass.lan`, `mqtt.hass.lan` (302 to `auth.ogizhelev.com`, then through).
   Add `code|esphome|mqtt.hass.lan` DNS records pointing at the Gateway if your LAN DNS has no `*.hass.lan` wildcard.
5. **Last**: `scripts/apply-apiserver-oidc.sh` (Talos config change; run only when no workflow is running) and
   `scripts/setup-oidc-kubeconfig.sh` for the new public-client kubeconfig. Keep the admin kubeconfig.
6. Clean up what Argo deliberately does not prune (`Prune=false`): `kubectl -n argocd delete application dex oauth2-proxy`,
   then the empty namespaces `dex` and `oauth2-proxy`, the Dex CRDs (`kubectl get crd -o name | grep dex.coreos.com |
   xargs kubectl delete`; Dex used Kubernetes storage, so they are empty once Dex is gone) and the stale Vault KV `dex`
   entry if present. Done on the prod cluster on 2026-12-11 except the Vault KV entry (needs a Vault token).
7. If the old Argo admin password was reused elsewhere, change it (F2).

Between merge and step 3/5 SSO (Argo UI, kubectl via OIDC) is down by design (replaced in one PR); use the admin kubeconfig.

## Backups

Not configured in this PR (L1). authentik state in PostgreSQL (users, group memberships, sessions) is **not**
backed up; everything else is in Git. Recovery from total DB loss: Argo recreates the cluster, authentik applies the
blueprints, users sign in with GitHub again. Use the break-glass entries above meanwhile.

## Unverified at PR time (check on first rollout)

- The internal-CA `.lan` certificate path of the tool hosts. (The embedded outpost must use the public URL as `authentik_host`; it ignores `authentik_host_browser`.)
- The GitHub team mapping against the real org (org-approval of the OAuth app).
- Envoy's source address against `AUTHENTIK_LISTEN__TRUSTED_PROXY_CIDRS` (symptom if wrong: login page loops).
- Talos `KubeAuthenticationConfig` issuer match including the trailing slash.
- Authentik 2026.11.0 is a fresh `.0`. Its bootstrap password hash must match the bundled Django's parameters exactly (pbkdf2_sha256, 1,000,000 iterations, 22-char alphanumeric salt) or the server refuses to start; `scripts/authentik-secrets.py` generates that format and a test pins it. If the server crash-loops with `AUTHENTIK_BOOTSTRAP_PASSWORD_HASH does not match`, re-seal with a hash from `docker run --rm -i ghcr.io/goauthentik/server:2026.11.0 hash_password`.
- Memory fit of 2+2 replicas on the two workers.
