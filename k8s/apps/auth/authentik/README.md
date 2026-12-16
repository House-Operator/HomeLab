# authentik — the homelab SSO

OIDC provider for Kubernetes (kubelogin, public client + PKCE), Argo CD, Vault and Grafana, and — through the embedded
proxy outpost — the login in front of tools without OIDC of their own (`code|esphome|mqtt.hass.lan`). Sign-in with the
GitHub org (teams become groups `House-Operator:<slug>`) only (the login page redirects straight to GitHub). Public at <https://auth.ogizhelev.com>.

Audit, rollout checklist and break-glass runbook: [`docs/auth-audit.md`](../../../../docs/auth-audit.md).
Access model and how to add teams/tools: [`docs/access.md`](../../../../docs/access.md).

| Path | What |
|---|---|
| `application.yaml` | Argo CD Application: upstream chart `authentik` (wave 2) + this directory's `values.yaml` and `manifests/` |
| `application-db.yaml`, `manifests-db/` | CloudNativePG cluster `authentik-db` (wave 1, 3 instances: 2 + 1 over the two workers); the operator generates `authentik-db-app` (no password in Git) |
| `values.yaml` | image (digest-pinned, Renovate), env, hardening, replicas/PDB/spread, blueprint mounts |
| `manifests/httproute.yaml` | `auth.ogizhelev.com` → `authentik-server` on the shared Gateway |
| `manifests/blueprint-github` | GitHub source, team→group mapping, org-membership policy (hand-written) |
| `manifests/blueprint-flows` | GitHub-only sign-in flow (hand-written; own flow so upgrades cannot reset it; passkey objects kept but unreachable) |
| `manifests/blueprint-apps` | OIDC providers/applications: kubernetes, argocd, vault, grafana (hand-written) |
| `manifests/blueprint-access`, `blueprint-tools` | **generated** from `access/access.yaml` — `python3 -I hack/lint/access.py` |
| `manifests/tools-referencegrant.yaml` | **generated** from `access/exposure.yaml` — lets the tool routes (in the tools' own namespaces) reach `authentik-server` |
| `manifests/authentik-secrets.sealedsecret.yaml` | `AUTHENTIK_*` settings + the values blueprints read with `!Env` — `scripts/authentik-secrets.py` |

## Things to know

- **Secrets**: `scripts/authentik-secrets.py` seals the authentik Secret *and* the three consumer Secrets (Argo CD, Vault,
  Grafana) in one run, so both sides of every client secret match. Re-running rotates them all; commit all four files.
- **Config is code**: don't click settings together in the admin UI — blueprints re-apply on file change, on a timer, and
  when an `!Env` value changes, and will overwrite UI edits of the objects they own.
- **Host name is part of every passkey** (WebAuthn RP ID): don't change `AUTHENTIK_WEB__BASE_URL`.
- **Tool NetworkPolicies** must admit only `app.kubernetes.io/name=authentik, component=server` in namespace `authentik`.
- `AUTHENTIK_BOOTSTRAP_PASSWORD_HASH`/`_EMAIL` are read only on the very first start (empty DB): they create `akadmin`.
- Chart and image versions move together on purpose (one appVersion for server + worker); Renovate bumps both.
- No DB backups yet (see `docs/auth-audit.md`, L1).
