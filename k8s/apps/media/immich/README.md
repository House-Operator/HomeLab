# immich

Photo library on the cluster. Full description, host runbook and the copy/delete procedures: [`docs/immich.md`](../../../../docs/immich.md).

| File | What |
|---|---|
| `application-storage.yaml`, `manifests-storage/` | PVC `photos` (storage class `hdd-photos`, RWO, Retain, shared like media-data) and the `protect-labelled-volumes` admission policy; the class itself is in `k8s/infra/storage/proxmox-csi/manifests-extra/` |
| `application-db.yaml`, `manifests-db/` | CloudNativePG cluster `immich-db` (VectorChord image) and its network policy |
| `application.yaml`, `values.yaml` | Immich chart 0.14.0 (server, machine learning, valkey) |
| `manifests/httproute.yaml` | generated from `access/exposure.yaml` (`immich.lan`) |
