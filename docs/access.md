# Access model — GitHub teams → roles, defined once

Everything that signs in goes through **authentik** (<https://auth.ogizhelev.com>, unit
[`k8s/apps/auth/authentik`](../k8s/apps/auth/authentik/README.md)). Its GitHub source turns a user's GitHub team
membership into the OIDC group `<org>:<team-slug>` (e.g. `House-Operator:viewonly`). What each group may do is decided
in **one file**: [`access/access.yaml`](../access/access.yaml). A generator writes that mapping into each system's native
config (and into authentik's own blueprints), and CI fails if anyone edits a generated block by hand or forgets to
regenerate.

Users sign in with **GitHub only**: the login page redirects straight to GitHub (no username/password form, no passkey
login), so GitHub's own 2FA/passkeys are the factor. The local break-glass account `akadmin` signs in at the stock flow,
`https://auth.ogizhelev.com/if/flow/default-authentication-flow/`. Group membership is refreshed from GitHub **only at a GitHub login**, so a removed team
member keeps access until their sessions/tokens expire (kept short on purpose: 1 h access tokens for the OIDC apps, 12 h
refresh for kubectl, 4 h for the proxied tools) — to cut someone off immediately, deactivate the user in authentik too.

| System | Where the mapping lands (generated) | Role values |
|---|---|---|
| Kubernetes (kubeconfig / kubectl) | `k8s/apps/auth/rbac/manifests/clusterrolebindings.yaml` (whole file) | ClusterRole: `cluster-admin`, `admin`, `edit`, `view` |
| Argo CD | `policy.csv` block in `k8s/infra/controllers/argocd/values.yaml` | `role:admin`, `role:readonly` |
| Vault | policies + external groups/aliases block in `k8s/apps/security/vault/manifests/configure-auth.yaml` (also deletes `github-*` identity groups that are no longer listed) | policy name (`admin`, or `access/vault-policies/<name>.hcl`) |
| Grafana | `role_attribute_path` in `k8s/infra/monitoring/kube-prometheus-stack/values.yaml` | `Admin`, `Editor`, `Viewer` (users in no listed team are rejected) |
| Who may **launch** each OIDC app | `k8s/apps/auth/authentik/manifests/blueprint-access.configmap.yaml` (whole file): authentik groups + application policy bindings | derived: every team listed for that system |
| SSO tools (code-server, ESPHome, MQTT Explorer on `*.hass.lan`; Prowlarr, Sonarr, Radarr, Frigate on `<name>.lan`; CCTV and noVNC on `<name>.ogizhelev.com`, public) | `systems.tools` in `access/access.yaml` → `blueprint-tools.configmap.yaml` (proxy providers, whole file); the routes are generated from `access/exposure.yaml` into each tool's own namespace | list of teams per tool (none has a read-only mode, so `viewonly` is not listed) |

A team that is **not** listed under a system has no access there — and cannot even launch the application in authentik.

| Team (GitHub slug) | Kubernetes | Argo CD | Vault | Grafana | hass.lan tools |
|---|---|---|---|---|---|
| `admins` | cluster-admin | role:admin | admin | Admin | allowed |
| `viewonly` | view (cannot read Secrets) | role:readonly | viewonly (no secret reads) | Viewer | — |

Anyone who is **not** a member of the GitHub org is refused at the source (policy `homelab-github-org-member`), even
with a valid GitHub account.

How a service gets its hostname, route and certificate: [exposure.md](exposure.md).

## Add a GitHub team

1. Create the team in GitHub (org → Teams). The **slug** is lowercase (team `ViewOnly` → `viewonly`); add its members (they must be org members).
2. Edit `access/access.yaml`: add the slug under `teams:` and a role under each `systems:` entry that should grant access.
   A new Vault policy needs a file `access/vault-policies/<name>.hcl` (no single quotes in it).
3. Regenerate and review the diff: `python3 -I hack/lint/access.py` (CI runs the same with `--check`).
4. Commit and merge. Nothing to do in authentik itself: the source reads **all** of the user's teams in the org at login
   and authentik re-applies its blueprints by itself when the mounted ConfigMaps change (allow a minute or two).
5. Vault only: the mapping is applied by the `configure-auth` hook, which runs on a **manual Sync** of the `vault` Application in Argo CD.
6. Members sign in again (new group claims are issued at login).

## Remove access / change a role

Edit `access/access.yaml` (delete the line or change the role), regenerate, merge. Vault: sync the `vault` app as above.
Already-issued tokens stay valid until they expire; a user with a live authentik session is only re-evaluated at their next
GitHub login. How long a removed user can still act, at most: authentik session 3 h; OIDC access tokens 1 h (kubectl
refresh token 3 h); tool hosts 3 h; Argo CD UI session 3 h (`users.session.duration`); Grafana 3 h
(`login_maximum_lifetime_duration`). To cut someone off at once, deactivate their authentik user and disable them in Grafana.

## Add a new SSO-protected tool

- **Tool without a login of its own** (the common case): add one entry under `systems.tools` in `access/access.yaml`
  (`title`, `host: <name>.lan` (or `<name>.hass.lan`), in-cluster `upstream`, `teams`) and regenerate. That creates the proxy provider, the
  application and the group binding. Then give the tool its own namespace (its Argo CD Application) and an entry in
  `access/exposure.yaml` with `tool: <name>`, `service: authentik-server`, `backend_namespace: authentik`, which generates the
  route inside the tool's directory and the ReferenceGrant towards authentik ([exposure.md](exposure.md)). Add a NetworkPolicy in the tool's chart that admits **only** the
  authentik server pods (copy `k8s/apps/home/esphome/templates/networkpolicy.yaml`) — without it the tool is reachable
  around the login. Its host joins the `lan-tls` certificate automatically (`python3 -I hack/lint/exposure.py`, see
  [exposure.md](exposure.md)); the LAN DNS name must resolve to the Gateway.
- **Tool with native OIDC** (like Argo CD, Grafana, Vault): add an OIDC provider + application to
  `blueprint-apps.configmap.yaml` (client id, redirect URIs, `!Env` client secret), add the secret to
  `scripts/authentik-secrets.py` (it seals the same value for authentik and for the tool), then map groups in the tool's
  config. `hack/lint/tests/test_authentik_blueprints.py` fails when an `!Env` key, a secret or an access binding is missing.

## Mobile apps and scripts (no browser login)

A tool behind the proxy outpost answers a request without a session with a redirect to the login page, which a native app or
a script cannot follow. The proxy providers keep **Intercept header authentication** on (the default), so a client may send
credentials with every request instead:

1. An `admins` member opens authentik (<https://auth.ogizhelev.com>) → user menu → **Settings → Tokens and app passwords** →
   **Create Token**, intent **App password**, and copies the key (shown once). Revoke it there to cut the client off.
2. The client uses **HTTP Basic**: user name = the member's authentik username, password = the app password. Example:
   `curl --user '<username>' https://frigate.lan/api/version` (type the app password at the prompt).
   The outpost still checks the application's group binding, so the token only opens tools its owner may open.
3. The client should keep the cookies the outpost returns; without them every request is re-authenticated (slower, more load
   on authentik). The Authorization header is removed before the request reaches the tool.

This is how the **Frigate iOS app** signs in: in the app's server settings use `https://frigate.lan` (the LAN certificate is
signed by the internal CA, which the phone must trust) and enter the basic-auth user name and the app password. An app
that has no basic-auth/custom-header field cannot use a tool behind the proxy; reach it over the VPN or through Home
Assistant instead. Bearer tokens are not an option: authentik only takes a JWT issued for the proxy provider there, not an app password.

## If authentik is down (break-glass)

See [auth-audit.md](auth-audit.md#break-glass-runbook): the Kubernetes admin client-certificate kubeconfig,
`argocd login --core`, Vault root token / unseal keys, and authentik's own recovery key.
