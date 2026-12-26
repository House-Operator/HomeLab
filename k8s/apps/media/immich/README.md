# immich

Photo library on the cluster. Full description, host runbook and the copy/delete procedures: [`docs/immich.md`](../../../../docs/immich.md).

| File | What |
|---|---|
| `application-storage.yaml`, `manifests-storage/` | static NFS PV/PVC `photos` (-> `hp:/hdd/photos`, Retain) and the `protect-labelled-volumes` admission policy |
| `application-db.yaml`, `manifests-db/` | CloudNativePG cluster `immich-db` (VectorChord image) and its network policy |
| `application.yaml`, `values.yaml` | Immich chart 0.14.0 (server, machine learning, valkey) |
| `manifests/httproute.yaml` | generated from `access/exposure.yaml` (`immich.lan`) |
