# external-dns secret

Argo CD syncs this directory (app `external-dns-config`). Commit the **Cloudflare API
token** Sealed Secret here.

Create a scoped token at Cloudflare → My Profile → API Tokens → Create Token with
**Zone:DNS:Edit + Zone:Read** on your zone, then:

```sh
kubectl create secret generic cloudflare-api-token -n external-dns \
  --from-literal=cloudflare_api_token='<CLOUDFLARE_API_TOKEN>' \
  --dry-run=client -o yaml \
| kubeseal --controller-namespace kube-system --controller-name sealed-secrets-controller \
    --format yaml > cloudflare-api-token.sealedsecret.yaml
# commit cloudflare-api-token.sealedsecret.yaml here.
```

Also remember to substitute in `../values.yaml`: `example.com` → your zone, and
`REPLACE_TUNNEL_ID` → your tunnel UUID.
