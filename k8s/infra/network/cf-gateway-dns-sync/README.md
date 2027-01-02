# cf-gateway-dns-sync

Keeps Cloudflare Gateway DNS **Override** rules in step with the Pi-hole local records (`*.lan`).

Why: the MikroTik router sends all DNS to the Cloudflare Gateway resolver `172.64.36.1` when **both**
Pi-holes are down. Without these rules that resolver answers NXDOMAIN for `router.lan`, `hass.lan` and the
other local names. With them it answers with the same private IPs the Pi-holes use.

- Source: the Pi-hole v6 API, its URL is in the SealedSecret (`dns.hosts`, `dns.cnameRecords`; CNAMEs that point to a local
  host record are resolved to that IP). The nodes may reach port 80 on both Pi-holes (router rule "Pi-hole
  exception", same as external-dns and nebula-sync).
- Target: one rule per distinct IP, named `homelab-lan <ip>`, traffic `dns.fqdn in {"a.lan" "b.lan" ...}`,
  action Override to that IP. Only rules whose name starts with `homelab-lan ` are ever created, changed or
  deleted. Other Gateway rules are never touched.
- AAAA: Cloudflare answers AAAA queries for an overridden name with NXDOMAIN (no IPv6 override exists). musl-based
  resolvers (Alpine, busybox, e.g. the novnc pod) treat that as "no such host" and fail the whole lookup while both
  Pi-holes are down. One more rule, `homelab-lan AAAA` (action Block, block page off, traffic
  `dns.fqdn in {all names} and dns.query_rtype == "AAAA"`, precedence 4999 so it is evaluated before the overrides),
  answers them with the null answer `::`; clients then use the IPv4 address at once. `blockAaaa: false` removes it.
- The Pi-hole is the single source of truth: a name listed twice (or as host record and CNAME) appears once,
  duplicate Cloudflare rules with the same name are reduced to one, and everything removed from the Pi-hole
  is removed from Cloudflare (the name leaves its rule; a rule no record maps to any more is deleted).
- Resilience: every API call is retried with exponential backoff and jitter (1 s, 2 s, 4 s, ... capped at 30 s,
  4 attempts; `Retry-After` is honoured) on network errors, timeouts and HTTP 408/429/5xx. Other errors (401,
  403, 400 ...) fail at once. One failing rule does not stop the others; any failure gives exit code 1.
- Logs never contain credentials: no URLs or headers are logged, every server answer is scrubbed of the token,
  account id, Pi-hole password/URL/host and session id, a log filter masks the same values again, and an
  unexpected exception is reported by type only (no traceback).
- Safety: refuses to touch Cloudflare if Pi-hole returns fewer than 5 records (for example a failed API call).
  `DRY_RUN=true` only prints the plan (the chart currently runs with `dryRun: false`).
- Runs once per hour, at minute 13 (`13 * * * *`), so a change in the Pi-hole reaches Cloudflare within
  about an hour. Not suspended, not dry run: it writes to Cloudflare.

| Path | What |
|---|---|
| `application.yaml` | Argo CD Application (local Helm chart, wave 0, `expect: degraded` for the k3d mirror: no credentials there) |
| `files/sync.py` | the sync script (Python standard library only); the only place it is edited |
| `templates/configmap.yaml` | copies `files/sync.py` into the ConfigMap the CronJob mounts at `/app` |
| `templates/cronjob.yaml` | the CronJob (non-root, read-only root filesystem); behaviour comes from `values.yaml` |
| `templates/credentials.sealedsecret.yaml` | `CF_API_TOKEN`, `CF_ACCOUNT_ID`, `PIHOLE_PASSWORD`, `PIHOLE_URL`, mounted as files in `/secrets` (not env vars) — created by `scripts/seal-cf-gateway-dns-sync.sh` (not there until step 3) |
| `values.yaml` | image pin (Renovate), `suspend`, `dryRun`, `schedule`, domain suffix (no credentials, no URLs) |

## 1. Create the Cloudflare API token

Use an **account-owned** token (it keeps working when a user leaves), never the Global API Key.

1. Find your **account id**: open the Cloudflare dashboard, choose the account; the URL is
   `https://dash.cloudflare.com/<ACCOUNT_ID>/...` (32 hex characters). Keep it, the seal script asks for it.
2. Dashboard > **Manage Account** > **Account API tokens** > **Create Token** > **Create Custom Token**
   (older UI: *My Profile > API Tokens* > *Create Custom Token*; an account-owned token is preferred).
3. Token name: `homelab-cf-gateway-dns-sync`.
4. **Permissions** (one row only):
   `Account` | `Zero Trust` | `Edit`
   Gateway rules are part of Zero Trust; there is no permission that covers only Gateway DNS rules, so this is
   the narrowest one that can write them. It cannot touch DNS zones, Workers, R2, billing or members.
   If the API later answers *403 / authentication error* on the rules endpoint, the row name in your UI may
   differ slightly (for example `Zero Trust Write`); pick the Zero Trust row with Edit/Write.
5. **Account Resources**: `Include` > `Specific account` > your account.
6. **Client IP Address Filtering**: leave empty. The cluster egresses through your WAN IP, which is dynamic;
   a filter would lock the job out after the next ISP address change.
7. **TTL**: set an end date (for example one year) and put a reminder in your calendar. The job logs the
   Cloudflare error code when the token has expired.
8. **Continue to summary** > **Create Token**. Copy the token now (it is shown once).
9. Check the token. Hidden prompts, so nothing lands in your shell history:
   ```bash
   read -rs CF_TOKEN; read -r CF_ACCT          # paste the token (hidden), then the account id
   curl -s -H "Authorization: Bearer $CF_TOKEN" \
     "https://api.cloudflare.com/client/v4/accounts/$CF_ACCT/tokens/verify" | python3 -m json.tool | grep -E '"status"|success'
   curl -s -o /dev/null -w "gateway rules: HTTP %{http_code}\n" -H "Authorization: Bearer $CF_TOKEN" \
     "https://api.cloudflare.com/client/v4/accounts/$CF_ACCT/gateway/rules"
   unset CF_TOKEN CF_ACCT
   ```
   Expected: `"status": "active"`, `success: true` and `gateway rules: HTTP 200`.

## 2. Pi-hole app password

Pi-hole v6 web UI of the primary > **Settings** > **Web interface / API** > **Advanced settings** (expert view) >
**Configure app password**. Use the generated app password (not the admin password). It can be revoked on its
own. The job only reads `/api/config/dns/hosts` and `/api/config/dns/cnameRecords` and logs out afterwards.

## 3. Seal the credentials

```bash
scripts/seal-cf-gateway-dns-sync.sh      # asks for token, account id, Pi-hole app password and Pi-hole URL
```
It writes `templates/credentials.sealedsecret.yaml` (strict scope, nothing secret on disk or argv). Commit it, open a PR,
merge, and wait until the `cf-gateway-dns-sync` app in Argo CD is Synced.

## 4. Run, check, pause

The chart is live (`suspend: false`, `dryRun: false`, `13 * * * *`). Run one job by hand to check it right away:

```bash
export KUBECONFIG=~/.kube/homelab-prod.yaml
kubectl -n cf-gateway-dns-sync create job --from=cronjob/cf-gateway-dns-sync run1
kubectl -n cf-gateway-dns-sync logs job/run1          # CREATE ... "applied"; a second run shows no changes
kubectl -n cf-gateway-dns-sync delete job run1
```
In Zero Trust > **Gateway** > **Firewall policies** > **DNS** the rules `homelab-lan <ip>` appear. To see a plan
without writing anything set `dryRun: true` in `values.yaml` (the log then ends in "DRY RUN (nothing written)");
to stop the job set `suspend: true`.

## 5. Test without stopping the Pi-holes

Queries from the VLANs are redirected to the Pi-holes, so ask Cloudflare from the router itself (its traffic
leaves through the WAN IP, which is what the Gateway location matches):
```bash
ssh router ':put [:resolve router.lan server=172.64.36.1]'      # expect 10.10.6.1
ssh router ':put [:resolve hass.lan server=172.64.36.1]'        # expect 10.10.4.60
```
Before the rules exist both commands fail. For the full test stop both Pi-hole containers and run
`dig router.lan` from a VLAN3/4/5 host: the router has switched to the emergency resolver and the name
resolves.

## Limits

- Only A records get an address. AAAA lookups get the null answer `::` (see above), PTR lookups nothing.
- The AAAA rule lists every name in one expression; if Cloudflare ever rejects it as too long, split it per IP set.
- Gateway must identify your location: the source IP has to be the one registered for the Gateway DNS
  location (keep its dynamic-IP / DDNS update working).
- There is a plan-dependent limit on the number of Gateway rules. This job needs one rule per distinct IP
  (about 14 at the moment).
- A retried create whose answer was lost can leave a duplicate rule; the next run removes it.
- To remove everything: delete the Argo app and the `homelab-lan *` rules in the dashboard.
