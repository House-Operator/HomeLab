# cloudflared — migrate the existing Cloudflare Tunnel into the cluster

cloudflared is the public ingress path: traffic enters Cloudflare → rides the tunnel →
cloudflared forwards it to the Cilium shared Gateway, which routes by hostname (HTTPRoute).
Per-hostname DNS is handled by **external-dns**, so publishing a service = adding an HTTPRoute.

## Migrate the tunnel (zero-downtime)
1. On the existing LXC: `cloudflared tunnel list` → note the **tunnel NAME** and **UUID**.
2. Find its credentials JSON (in order): `/root/.cloudflared/<UUID>.json`,
   `~/.cloudflared/<UUID>.json`, `/etc/cloudflared/<UUID>.json`. Copy it out securely (scp).
3. Seal it as `cloudflared-credentials` and commit **only** the SealedSecret here:
   ```sh
   kubectl create secret generic cloudflared-credentials -n cloudflared \
     --from-file=credentials.json=./<UUID>.json --dry-run=client -o yaml \
   | kubeseal --controller-namespace kube-system --controller-name sealed-secrets-controller \
       --format yaml > cloudflared-credentials.sealedsecret.yaml
   ```
4. Put the real UUID into `deployment.yaml` (replace `REPLACE_TUNNEL_ID`) and into
   external-dns `values.yaml` (`--default-targets=<UUID>.cfargotunnel.com`).
5. Delete any old static per-hostname `ingress:` rules from the LXC config — this cluster
   uses one catch-all rule; external-dns owns the per-hostname CNAMEs.
6. Once both in-cluster replicas register (`cloudflared tunnel info <NAME>`), disable the
   LXC connector: `systemctl disable --now cloudflared`. A tunnel supports multiple
   connectors, so the cutover is seamless.

> If you can't retrieve the JSON, use a token instead (`cloudflared tunnel token <NAME>`),
> but that moves ingress config to the Cloudflare dashboard and breaks the GitOps catch-all
> model — prefer the credentials file.

## Notes
- TLS to origin uses `noTLSVerify` (in-cluster hop to the Gateway's internal-CA cert; the
  public Browser→Cloudflare leg is still TLS).
- Protocol is QUIC (UDP 7844 egress). If UDP is blocked, set `protocol: http2` in the ConfigMap.
- **Security:** anything you give an HTTPRoute becomes publicly reachable. Protect admin UIs
  with Cloudflare Access (Zero Trust) policies before routing them.
