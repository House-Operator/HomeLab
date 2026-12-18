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

## Home Assistant integration (native API only, no MQTT)

The devices have **no MQTT client**: every entity reaches Home Assistant through its native API (port 6053,
Noise-encrypted, key = `k8s_api_encryption_key` in `secrets.yaml`) and the `esphome` integration. Home Assistant
runs on the pod network, so mDNS/zeroconf discovery (and with it the "Discovered" card) does **not** work: each device
is added **once, by IP**: Settings -> Devices & services -> Add integration -> ESPHome -> host = the IP below, port 6053,
paste the encryption key. After that Home Assistant reconnects by itself, also after restarts and device reboots.

| Device (config)                 | IP (seen on the LAN)                         |
|---------------------------------|----------------------------------------------|
| bt-proxy (bluetooth-proxy)      | 10.10.4.105                                  |
| adrian (adrians-room-ac)        | 10.10.4.100                                  |
| bedroom-ac                      | 10.10.4.101                                  |
| dinning-room-ac                 | 10.10.4.102                                  |
| livingroom-ac                   | 10.10.4.103                                  |
| garage                          | 10.10.4.104                                  |
| kitchen-spot-lights             | 10.10.4.106                                  |
| zigbee                          | 10.10.4.107                                  |
| domofon                         | 10.10.4.122                                  |
| wemos-relay                     | 10.0.100.2 (WireGuard tunnel address)        |
| esp32-voip (door-intercom)      | not announced; look it up in your router     |

Checks: the Home Assistant pod reaches port 6053 on all of the above (verified with a TCP connect from the pod).
Because there is no mDNS, **the IP must not change**: Home Assistant cannot find a device that moved. Give each device a
DHCP reservation (or enable its `manual_ip:`, commented out in some configs). To verify afterwards: Settings -> Devices &
services -> ESPHome lists all 11 devices as connected, and nothing is left under Settings -> MQTT.

Rolling this out: flash each device (the dashboard shows an update per device once this is merged), then add it as above.
Retained discovery messages of the old MQTT setup stay on the broker (`homeassistant/#` and `esphome/discover/#`);
clear them with MQTT Explorer (delete the topics) or Home Assistant will recreate the old MQTT entities if you ever
add the MQTT integration again.
