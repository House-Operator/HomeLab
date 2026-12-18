# ESPHome Device Builder (namespace `haos` (next to Home Assistant))

LAN-only dashboard at `https://esphome.hass.lan/`, behind authentik SSO (`k8s/apps/auth/authentik`, admins only; the dashboard has
no login of its own, and the NetworkPolicy lets only the authentik server pods reach it). The 11 devices keep their API keys; Home Assistant connects to them
by IP, so nothing changes for them when the dashboard moves.

## Device configs and secrets (GitOps)

The device YAMLs live in `esphome/` (and the shared packages in `esphome/common/`) and are shipped **verbatim**:
`templates/configmap.yaml` renders one ConfigMap per device (`esphome-<name>`, picked up automatically from `esphome/*.yaml`)
plus `esphome-common`. The Deployment mounts each device file at `/config/<name>.yaml`, `common/` at `/config/common`, and
`secrets.yaml` from the Secret `esphome-secrets`, all read-only over the writable `esphome-config` PVC (which keeps
the dashboard's `.esphome/` state). Consequently the dashboard cannot save edits to these files: change the YAML in git. A config
change rolls the pod (checksum annotation); adding a device = adding `esphome/<name>.yaml`, nothing else.

`esphome/secrets.yaml` is **git-ignored** and must never be committed. Only its sealed form,
`templates/secrets.sealedsecret.yaml`, is in git. After changing the local `secrets.yaml`, re-seal it:

```sh
scripts/seal-esphome-secrets.sh   # cluster controller via $KUBECONFIG_HOMELAB, or offline with KUBESEAL_CERT=<cert.pem>
```

Notes: no mDNS in the pod network: device status is by ping (`ESPHOME_DASHBOARD_USE_PING=true`), and OTA works by address, so
devices with `use_address:` or a static IP are fine; `*.local` names will not resolve from the pod. Do not flash from the old
add-on and this dashboard at the same time.
