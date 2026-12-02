# Proxmox CSI — credential secret

The CSI controller needs a Proxmox API token. The whole cluster config (URL, region,
token) lives in **one Sealed Secret** `proxmox-csi-config` (key `config.yaml`) in the
`csi-proxmox` namespace — plaintext never goes in git.

> `region: homelab` below **must match** `topology.kubernetes.io/region` on the nodes
> (set in the Talos machine config, `tofu/modules/talos-cluster/config.tofu` → `csi_region`).

## 1. Create a least-privilege Proxmox token (run on node `hp`)

```sh
pveum role add CSI -privs "VM.Audit VM.Config.Disk Datastore.Allocate Datastore.AllocateSpace Datastore.Audit"
pveum user add kubernetes-csi@pve
pveum aclmod / -user kubernetes-csi@pve -role CSI
pveum user token add kubernetes-csi@pve csi -privsep 0
# note the returned token UUID; token_id is  kubernetes-csi@pve!csi
```

## 2. Build config.yaml (do NOT commit this plaintext)

```sh
cat > config.yaml <<'YAML'
clusters:
  - url: https://10.10.6.5:8006/api2/json
    insecure: true
    region: homelab
    token_id: "kubernetes-csi@pve!csi"
    token_secret: "<PROXMOX_TOKEN_UUID>"
YAML
```

## 3. Seal it and commit only the SealedSecret

```sh
kubectl create secret generic proxmox-csi-config \
  --namespace csi-proxmox \
  --from-file=config.yaml=config.yaml \
  --dry-run=client -o yaml \
| kubeseal --format yaml \
    --controller-namespace kube-system --controller-name sealed-secrets-controller \
> proxmox-csi-config.sealedsecret.yaml

shred -u config.yaml
# commit proxmox-csi-config.sealedsecret.yaml into THIS directory (extra/); Argo will
# sync it, the Sealed Secrets controller decrypts it, and the CSI controller mounts it.
```
