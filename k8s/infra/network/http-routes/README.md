# HTTPRoutes — automatic public exposure

Drop an `HTTPRoute` here (app `http-routes` syncs this dir) and the service becomes
publicly reachable — no manual Cloudflare step:

1. The route attaches to the shared Gateway (`parentRefs: shared/gateway`, `sectionName: https`).
2. **external-dns** sees the hostname and creates a proxied CNAME → the tunnel.
3. **cloudflared** forwards the request to the Gateway, which routes by hostname to your Service.

## Template
```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: <app>
  namespace: <app-namespace>
spec:
  parentRefs:
    - name: shared
      namespace: gateway
      sectionName: https
  hostnames:
    - <app>.example.com        # under your Cloudflare zone
  rules:
    - matches:
        - path: { type: PathPrefix, value: / }
      backendRefs:
        - name: <service-name>
          port: <service-port>
```

## Security
Every route here is **public**. For admin UIs (Argo CD, Hubble, Prometheus) put a
**Cloudflare Access** (Zero Trust) policy in front, or keep them off the public Gateway and
reach them via `kubectl port-forward`. `grafana.yaml` is included as a working example —
it still has its own login; add Access for defense-in-depth.
