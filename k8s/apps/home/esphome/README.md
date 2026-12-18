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

## Home Assistant integration (native API; MQTT only for discovery)

Entities reach Home Assistant through the **native API** (port 6053, Noise-encrypted, key = `k8s_api_encryption_key` in
`secrets.yaml`) and the `esphome` integration, never as MQTT entities. Home Assistant runs on the pod network, so mDNS
discovery does not reach it. Instead every device keeps a small MQTT client (`common/base.yaml`: `discovery: false`,
`discover_ip: true`, `topic_prefix: null`) whose only job is to announce itself on the broker (mosquitto of the
zigbee2mqtt unit) as `esphome/discover/<name>` with its IP. The `esphome` integration subscribes to `esphome/discover/#`,
so a new or re-flashed device shows up under Settings -> Devices & services as **Discovered**: click Configure and paste
the encryption key.

This needs Home Assistant's **MQTT integration** (Settings -> Devices & services -> Add integration -> MQTT, broker
`mosquitto.zigbee2mqtt.svc.cluster.local`, port 1883, the broker credentials): the `esphome/discover/#` hook of the ESPHome
integration is served by it. Add it only AFTER the retained topics `homeassistant/#` of the old MQTT-entity setup are deleted
from the broker (MQTT Explorer), otherwise it brings the old duplicate MQTT entities back. The devices publish no MQTT
entities any more, so after that the MQTT integration lists nothing from them.

Not discovered (add by IP: Settings -> Devices & services -> Add integration -> ESPHome -> host, port 6053, key):
`esp32-voip` (door-intercom; it does not include `common/base.yaml`) and any device that is not yet flashed with this config.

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

The Home Assistant pod reaches port 6053 on all of the above (TCP connect from the pod). Because Home Assistant has no
mDNS, a device whose **IP changes** is only found again through its next `esphome/discover` announcement: still give each
device a DHCP reservation (or enable its `manual_ip:`, commented out in some configs).

Checks afterwards: Settings -> Devices & services -> ESPHome lists the devices as connected, and the MQTT integration shows
**no** devices/entities from them. If it does, retained discovery topics of the old setup are still on the broker: delete
`homeassistant/#` (and the stale `esphome/discover/adrian-ac`) with MQTT Explorer.

Rollout: merge, flash each device from the dashboard; a device announces itself on the next boot.

Other discovery (Cast, AirPlay, SSDP, DHCP) of *non-ESPHome* devices still does not work from the pod network
(Apple TV / LG webOS: add by IP, or run Home Assistant with `hostNetwork`, see the Home Assistant README).
