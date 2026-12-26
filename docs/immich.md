# Immich - the photo library

One place for every photo: Immich on the cluster, the originals on one volume in the Proxmox ZFS dataset `hdd/photos`.
Unit: `k8s/apps/media/immich/` (Argo CD apps `immich-storage` -> `immich-db` -> `immich`). LAN URL: <https://immich.lan>.

## How the storage is shared (the media-stack model)

Same pattern as `media-data` in `k8s/apps/media/media-stack`: ONE volume, a CSI zvol on its own Proxmox storage, shared by several pods.

| | media-data | photos |
|---|---|---|
| Proxmox storage / dataset | `hdd-media` = `hdd/k8s/prod-media` (quota 560G) | `hdd-photos` = `hdd/photos` (quota 4T) |
| StorageClass | `hdd-media`, reclaim **Delete** | `hdd-photos`, reclaim **Retain** |
| Access | RWO: one *node*, many pods, pinned with `nodeSelector` to the GPU node | the same: Immich and the downloaders run on the GPU node |
| Filesystem | xfs, `noatime`, grown online | the same, 64k volblocksize (large files) |
| Identity | uid/gid 1000, `fsGroup` + `OnRootMismatch` | the same |

The machine-learning pod does not mount the volume, so it runs on any worker (and `descheduler` never moves a pod that mounts an
`hdd-*` volume). Layout of the volume (created by Immich's `layout` init container, as uid 1000):

| Folder | Who writes | Immich sees it as |
|---|---|---|
| `library/` | Immich only (phone uploads, web UI, `immich-go`) | `/data`, read-write: managed library, `thumbs/`, `encoded-video/`, `backups/` |
| `import/` | you, by hand (`rsync` from the old disks) | `/import`, **read-only** external library |
| `icloud/` | the iCloud downloader (`icloudpd`) | `/icloud`, **read-only** external library |
| `google/` | the Google Drive / Takeout downloader (`rclone`) | `/google`, **read-only** external library |

Immich only reads `import/`, `icloud/` and `google/`, so a mistake in Immich cannot delete those originals; `library/` is the only
place it writes and deletes. The downloaders mount the whole claim read-write on their own folder.

## Protection against losing the library (outermost first)

1. **ZFS**: `hdd/photos@baseline` is held, so `zfs destroy -r hdd/photos` is refused; the zvol gets a held snapshot as well, and
   sanoid keeps hourly/daily/weekly/monthly snapshots (a photo deleted in Immich - trash: 30 days - or by `rm` is recoverable).
2. **StorageClass `hdd-photos` is `Retain`**: deleting the PVC leaves the PV (`Released`) and the zvol. To use it again:
   `kubectl patch pv <pv> -p '{"spec":{"claimRef":null}}'`, then create a PVC with `volumeName: <pv>`.
3. **Admission policy** `protect-labelled-volumes`: the PVC cannot be deleted while labelled `homelab/protected=true`.
   To delete on purpose: stop self-heal on `immich-storage`, then `kubectl label pvc photos -n immich homelab/protected-`.
4. **Argo CD** never prunes or cascade-deletes it (`Prune=false,Delete=false`).

Adding and removing photos is unaffected by all of this. None of it is a backup: an off-box copy is still to do (see "Next steps").

## Host runbook (`hp`, as root) - recorded in `docs/host-prep.md` §7

```sh
# 1. dataset (created 2026-12-26) -> Proxmox storage hdd-photos
zfs create hdd/photos && zfs snapshot hdd/photos@baseline && zfs hold keep hdd/photos@baseline
zfs set quota=4T hdd/photos
pvesm add zfspool hdd-photos --pool hdd/photos --content images,rootdir --sparse 1 --blocksize 64k --nodes hp

# 2. after the PVC is bound (zvol name = vm-9999-<pv name>): pin it too
zfs list -r -t volume hdd/photos
zfs snapshot hdd/photos/vm-9999-pvc-<id>@protect && zfs hold keep hdd/photos/vm-9999-pvc-<id>@protect

# 3. scheduled snapshots of the dataset and its zvol (sanoid only prunes its own autosnap_* snapshots)
apt install sanoid
cat > /etc/sanoid/sanoid.conf <<'EOT'
[hdd/photos]
        use_template = photos
        recursive = yes
[template_photos]
        hourly = 24
        daily = 30
        weekly = 8
        monthly = 12
        autosnap = yes
        autoprune = yes
EOT
systemctl enable --now sanoid.timer
```

## Copy the old data in (by hand)

The old disk is the zvol `hdd/vm113` (ext4), mounted read-only at `/mnt/vm113-ro`. The photo volume is a zvol too, so it can be
mounted on the host - **only while no pod has it attached** (two writers on one xfs = corruption):

```sh
kubectl -n immich scale deploy/immich-server --replicas=0          # and every downloader that mounts `photos`
PV=$(kubectl -n immich get pvc photos -o jsonpath='{.spec.volumeName}')       # pvc-<id>
ssh hp "qm list; qm config 4140 | grep -c $PV"                       # 0 = not attached to the GPU node's VM
ssh hp "mkdir -p /mnt/photos && mount -o noatime /dev/zvol/hdd/photos/vm-9999-$PV /mnt/photos"
rsync -aHX --info=progress2 --chown=1000:1000 /mnt/vm113-ro/Photos/ /mnt/photos/import/vm113-Photos/     # on hp
rsync -rcn --itemize-changes /mnt/vm113-ro/Photos/ /mnt/photos/import/vm113-Photos/                      # verify: lists differences
umount /mnt/photos
kubectl -n immich scale deploy/immich-server --replicas=1
```
Then in Immich: Administration -> External Libraries -> add `/import/<folder>` -> scan. External files stay where they are.
For a small copy while everything runs, stream it through a short-lived pod on the same node instead of the host mount.

## Deleting the old zvol, once everything needed is copied and compared

```sh
zfs snapshot hdd/photos/vm-9999-$PV@pre-vm113-delete
umount /mnt/vm113-ro
zfs rename hdd/vm113 hdd/vm113-delete-after-<date>     # soft delete: keep it for a few weeks
zfs destroy hdd/vm113-delete-after-<date>              # frees ~2.3 TiB; irreversible
```

## Database

CloudNativePG cluster `immich-db` (2 instances, NVMe). Image `cloudnative-vectorchord` (Postgres 17 + VectorChord + pgvector).
The app role is not a superuser: after bumping the image run `ALTER EXTENSION vchord UPDATE;` once as the Postgres superuser
(`kubectl cnpg psql immich-db -n immich -- -d immich`).

## Next steps

- **Downloaders** (separate PR, same volume and node): `icloudpd` (iCloud, needs your Apple login with 2FA, re-login about every
  90 days) and an `rclone` job for Google Drive. Google Photos has no download API for whole libraries since 2025, so the practical
  route is a scheduled Takeout export to Drive, pulled by `rclone` into `google/` and loaded with `immich-go`.
- **Backups**: barman object store for `immich-db` (R2) and an off-box copy of the volume.
- **Public access** (phones away from home): currently LAN only.
