# Exposing a service (HTTPRoutes and TLS)

Everything reachable through the shared Gateway is declared **once** in [`access/exposure.yaml`](../access/exposure.yaml).
A generator turns each entry into an HTTPRoute that lives **in the owning app's own directory and namespace**, and keeps
the one LAN certificate in sync. There is no per-app listener, certificate or redirect to write.

| `scope` | Hostname | Path to the service |
|---|---|---|
| `lan` | `<name>.lan` | Pi-hole DNS (external-dns) -> Gateway, HTTPS on the `lan-tls` listener (internal CA) |
| `public` | `<name>.ogizhelev.com` (or the bare `ogizhelev.com`) | Cloudflare (proxied CNAME by external-dns) -> tunnel -> Gateway `https` listener (`https-apex` for the bare domain) |
| `both` | both | both of the above, one route |

Plain HTTP on `*.lan` is never served: the single route `k8s/infra/network/gateway/manifests/https-redirect.yaml`
redirects every `http://<host>.lan` to HTTPS. Public TLS terminates at Cloudflare.

## Add a deployment

1. Put its manifests/chart in its own unit directory (`k8s/apps/<group>/<name>/`) with its Argo CD Application; its
   destination namespace is the namespace of the route.
2. Add one entry to `access/exposure.yaml`:

   ```yaml
   entries:
     myapp:
       namespace: myapp            # must equal the Application's destination namespace
       service: myapp
       port: 8080
       scope: both                 # lan | public | both
       public: myapp.ogizhelev.com # exactly ONE label under the domain (see below)
       lan: myapp.lan
       route_file: k8s/apps/home/myapp/manifests/httproute.yaml   # inside the app's directory
   ```

3. `python3 -I hack/lint/exposure.py` — writes the route and adds `myapp.lan` to the `lan-tls` certificate
   (`certificates.yaml`). Commit all of it. CI runs `--check` and fails on drift.

Optional entry fields: `annotations`, `note` (a comment in the generated file), `rules` (extra exact-path routes to another
Service, e.g. Vault's raft snapshot), `backend_namespace` + `grant_file` (route to a Service in another namespace; a
ReferenceGrant is generated), `plain_http` (temporary exception that also attaches to the plain-HTTP listener).
A chart that renders its own route from values (Argo CD, lpr) is declared with `managed:` — the generator then only checks that
the chart's values (hosts and `sectionName`s) agree with the registry.

SSO-protected tools without a login of their own (`code|esphome|mqtt .hass.lan`, `prowlarr|sonarr|radarr|frigate .lan`, and the public `cctv|novnc .ogizhelev.com`) are declared in `access/access.yaml`
([access.md](access.md): host, upstream, teams) AND get a registry entry with `tool: <name>` (CI fails without one). Their
route is generated into the tool's own directory/namespace and points at `authentik-server` (`backend_namespace: authentik`,
`grant_file`: the ReferenceGrant in the authentik unit); their host joins the same certificate.

## What CI enforces (`hack/lint/exposure.py --check`)

- generated routes and the certificate SAN list are up to date;
- no HTTPRoute exists outside the registry (except the central redirect and the legacy `temp-network` proxies);
- a route's namespace equals the destination namespace of the Application whose directory holds it;
- nothing but the central redirect attaches to the plain-HTTP `lan` listener;
- chart-managed routes agree with the registry.

## Public names: one label only

Cloudflare's free Universal certificate covers `ogizhelev.com` and `*.ogizhelev.com`, **not** `a.b.ogizhelev.com`. Use
`code-dev.ogizhelev.com`, not `code.dev.ogizhelev.com`; deeper names need Cloudflare's paid Advanced Certificate Manager
(uploading your own certificate needs a Business plan). The generator rejects deeper public names. The bare domain itself is
allowed (`public: ogizhelev.com`): a wildcard listener does not match it, so the route attaches to the `https-apex` listener.

## Trust

`*.lan` certificates are signed by the cluster's internal CA (`internal-ca`): browsers and any non-browser client of an
HTTPS `.lan` name must trust it.
