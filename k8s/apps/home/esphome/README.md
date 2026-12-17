# ESPHome Device Builder (namespace `haos` (next to Home Assistant))

LAN-only dashboard at `https://esphome.hass.lan/`, behind authentik SSO (`k8s/apps/auth/authentik`, admins only; the dashboard has
no login of its own, and the NetworkPolicy lets only the authentik server pods reach it). The 11 devices keep their API keys; Home Assistant connects to them
by IP, so nothing changes for them when the dashboard moves.

## Migrating the device configs (once)

The add-on's files are on VM 106 under `/mnt/data/supervisor/addon_configs/5c53de3b_esphome`
(`*.yaml` incl. `secrets.yaml`; not `.esphome/` build dirs, which are re-created in the cache PVC).
Copy them into the `esphome-config` PVC with a temporary pod, then restart the Deployment.
Do not flash from both dashboards at the same time. No mDNS in the pod network: device status is by ping
(`ESPHOME_DASHBOARD_USE_PING=true`), and OTA works by address, so devices with `use_address:` or a static
IP are fine; `*.local` names will not resolve from the pod.
