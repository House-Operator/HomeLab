# oauth2-proxy — Dex SSO front door for `hass.lan`

Tools without OIDC of their own (code-server, ESPHome Device Builder, MQTT Explorer) live under **one host**, so one Dex login
(cookie) covers all of them. Home Assistant itself is `https://hass.lan/` too.

| URL | Tool |
|---|---|
| `https://hass.lan/code/` | code-server (edits the HA config — admins only) |
| `https://hass.lan/esphome/` | ESPHome Device Builder |
| `https://hass.lan/mqtt/` | MQTT Explorer |

All of `hass.lan` is HTTPS: `http://hass.lan/...` redirects to it (route in the home-assistant chart). TLS listener `lan-tls-hass`, internal CA — trust it like for argocd.lan/grafana.lan. Clients that cannot trust the CA (e.g. the companion app) can use `http://10.10.4.63:8123` (Home Assistant's own LoadBalancer IP) as their internal URL.

## How it works
`Gateway (hass.lan, HTTPS)` → `oauth2-proxy` (login with Dex = GitHub, group check) → strips the path prefix → tool. The tools
accept traffic **only from this namespace** (NetworkPolicy in each chart), so the proxy cannot be bypassed from inside the cluster.
ESPHome additionally gets `X-Forwarded-Prefix: /esphome` (set by the route) so it renders its `<base href>` correctly.

## Who may log in
`allowedGroups` in `values.yaml` is **generated** from `systems.hass-tools` in `access/access.yaml` — edit that file, run
`python3 -I hack/lint/access.py`, see `docs/access.md`. The ViewOnly team is deliberately not listed (the tools can change things).

## First deployment (once)
The Dex client `hass-sso` and the sealed secret are created by one command (needs an admin kubeconfig; nothing in plaintext on disk):

```sh
scripts/dex-config-edit.sh add-client hass-sso https://hass.lan/oauth2/callback oauth2-proxy oauth2-proxy-secrets \
  --out k8s/apps/auth/oauth2-proxy/templates/oauth2-proxy.sealedsecret.yaml --name "Home Assistant tools"
```
It adds the client to Dex's sealed config (`k8s/apps/auth/dex/manifests/dex-config.sealedsecret.yaml`) and replaces the placeholder
SealedSecret of this unit (CI fails while the `SEALED-PLACEHOLDER` marker exists). Commit both files, merge, then restart Dex —
`kubectl -n dex rollout restart deploy/dex` (it does not reload its config). Re-running the command rotates the cookie secret
(everyone is logged out once), the Dex client secret is kept.

## Add another tool on `hass.lan`
1. Add an entry to `services` in `values.yaml` (`name`, `path`, `upstream`, optional `forwardedPrefix: true` for apps that render their own
   `<base href>` from `X-Forwarded-Prefix`). The upstream must work under a stripped prefix: relative asset/WebSocket URLs.
2. In the tool's own chart add a NetworkPolicy that allows ingress only from namespace `oauth2-proxy` / pod
   `app.kubernetes.io/name=oauth2-proxy` (copy `k8s/apps/home/esphome/templates/networkpolicy.yaml`), and **no** HTTPRoute of its own.
3. If it is not `viewonly`-safe, nothing else to do; to let another team in, change `access/access.yaml`.

A tool on a **different host** (e.g. `frigate.lan`) needs its own instance of this chart (second Application with its own `host`, TLS
listener and Dex client) — cookies are per host.
