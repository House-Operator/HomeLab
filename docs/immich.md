# Immich - one clean, deduplicated photo library

Every photo ends up in ONE place: Immich on the cluster, the files on one volume in the Proxmox ZFS dataset `hdd/photos`.
Unit: `k8s/apps/media/immich/` (Argo CD apps `immich-storage` -> `immich-db` -> `immich`). LAN URL: <https://immich.lan>.

## Storage (the media-stack model)

Same pattern as `media-data` in `k8s/apps/media/media-stack`: a CSI zvol on its own Proxmox storage, mounted by pods pinned to one node.

| | media-data | photos |
|---|---|---|
| Proxmox storage / dataset | `hdd-media` = `hdd/k8s/prod-media` (quota 560G) | `hdd-photos` = `hdd/photos` (quota 4T) |
| StorageClass | `hdd-media`, reclaim **Delete** | `hdd-photos`, reclaim **Retain** |
| Access | RWO: one *node*, many pods, `nodeSelector` to the GPU node | RWO: the Immich server on the GPU node |
| Filesystem | xfs, `noatime`, grown online | the same, 64k volblocksize (large files) |
| Identity | uid/gid 1000, `fsGroup` + `OnRootMismatch` | the same |

Only the Immich server mounts `photos` (whole, at `/data`: `library/`, `upload/`, `thumbs/`, `encoded-video/`, `backups/`).
Nothing else touches the library files: every source is loaded through Immich's API, so a downloader or an import can never
delete or overwrite a photo that is already there. The machine-learning pods do not mount the volume and run on the two CPU workers.

## Protection against losing the library (outermost first)

1. **ZFS**: `hdd/photos@baseline` is held, so `zfs destroy -r hdd/photos` is refused; the zvol gets a held snapshot as well, and
   sanoid keeps hourly/daily/weekly/monthly snapshots (a photo deleted in Immich - trash: 30 days - or by `rm` is recoverable).
2. **StorageClass `hdd-photos` is `Retain`**: deleting the PVC leaves the PV (`Released`) and the zvol. To use it again:
   `kubectl patch pv <pv> -p '{"spec":{"claimRef":null}}'`, then create a PVC with `volumeName: <pv>`.
3. **Admission policy** `protect-labelled-volumes`: the PVC cannot be deleted while labelled `homelab/protected=true`.
   To delete on purpose: stop self-heal on `immich-storage`, then `kubectl label pvc photos -n immich homelab/protected-`.
4. **Argo CD** never prunes or cascade-deletes it (`Prune=false,Delete=false`).

Adding and removing photos is unaffected. None of it is a backup: an off-box copy is still to do (see "Next steps").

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

## Loading photos: one pipeline, every source

All sources go through [`immich-go`](https://github.com/simulot/immich-go), which uploads through the Immich API. Immich refuses a
file it already has (same checksum), and immich-go also skips what the server has by name/date/size, stacks RAW+JPEG and burst
photos, and reads Google Takeout and Apple exports (also as zip files) with their dates and albums. Setup once: create the admin
account in the web UI, then *Account settings -> API keys* for a key; run immich-go anywhere that can reach `https://immich.lan`
(for the old disk: on `hp` itself, the `.lan` certificate comes from the internal CA, so pass the CA or `--skip-verify-ssl`).
Always run with `--dry-run` first; flags differ per version (`immich-go upload from-folder --help`).

| Source | How | Notes |
|---|---|---|
| Old disk `hdd/vm113` (ext4, mounted read-only at `/mnt/vm113-ro`) | on `hp`: `immich-go upload from-folder --server https://immich.lan --api-key $KEY /mnt/vm113-ro/Photos` (then the other photo folders) | no copy step and no staging: it reads the read-only mount directly. Non-photo files (containers, tarballs) are ignored. |
| Zip files (later) | `immich-go upload from-folder` / `from-google-photos` on the zip | drop them anywhere readable, no need to unzip |
| Google Photos | Google Takeout export (a scheduled export lands in Drive), then `immich-go upload from-google-photos <takeout zips>` | keeps albums and the real photo dates from the JSON sidecars. There is no download API for a whole library any more. |
| Google Drive photos | `rclone copy drive:<folder> <staging>` then `from-folder` | |
| iCloud, 2 accounts | `icloudpd` per account into its own staging folder, then `from-folder` (or Apple's privacy.apple.com export + `immich-go upload from-icloud`) | Advanced Data Protection must be off for `icloudpd`; 2FA re-login about every 90 days; the two accounts need separate sessions. |

Before the big load, find the exact duplicates inside the old disk and note how much space they would save (read-only, no changes):
`nice ionice -c3 jdupes -r -S -q /mnt/vm113-ro/Hitachi /mnt/vm113-ro/1TB_symlink /mnt/vm113-ro/Temp /mnt/vm113-ro/Photos > /root/vm113-dupes.txt`.
`Temp` and `1TB_symlink` look like copies of each other. immich-go would skip them anyway; this just tells you what you can delete.

Then, in Immich, clean up what is not byte-identical:
- Administration -> Jobs: let *Smart Search* finish, then run *Duplicate Detection*; Immich groups the same photo at another size,
  quality or format (a HEIC next to its JPG). Settings -> Machine Learning -> Duplicate Detection sets how strict it is.
- Utilities -> Review duplicates: keep the best, trash the rest, or keep all (trash is emptied after 30 days).

## Availability and GPU transcoding

| Part | Replicas | Where | Survives |
|---|---|---|---|
| Server | 2 | both on the GPU node (the RWO library volume is attached there) | a pod restart or a rollout; **not** the loss of the GPU node |
| Machine learning | 2 | one per CPU worker (anti-affinity, never on the GPU node), model cache on `emptyDir` | the loss of one worker; each pod downloads its models on start |
| Database | 2 CNPG instances | one per CPU worker | a primary failure (automatic failover) |
| Valkey | 1 | any | a throw-away queue; jobs are re-queued from the database |

The server needs no more nodes than one until the library is on a volume that more than one node can mount (RWX); that is a
different storage design from the media-stack model used here.

**GPU slots.** The GPU node advertises 4 time-sliced `nvidia.com/gpu` slots: frigate 1, jellyfin 1, immich server 2. All are in
use, so the server rolls out with `maxSurge: 0` (a surge pod could never be scheduled) and a fifth GPU consumer needs the
slots raised in the nvidia device plugin first.

**Turning NVENC on (once, in the UI).** The pods get the GPU and the encoder libraries from the manifests, but Immich still
transcodes on the CPU until Administration -> Settings -> Video Transcoding -> *Hardware acceleration* is set to
*NVENC* (tick hardware decoding as well). It is not set from a config file on purpose: `IMMICH_CONFIG_FILE` makes the whole
settings page read-only, which would also lock the job concurrency settings. The setting lives in the database.
Check it works with `kubectl -n immich exec deploy/immich-server -- nvidia-smi` while a video is converting.

**Missing thumbnails ("error loading image").** A restart or a database failover during an import can cut thumbnail and metadata
jobs short, leaving assets with only the original. The original still opens, the grid does not. In Administration -> Jobs run
*Extract Metadata* and *Generate Thumbnails* with **Missing**, then *Encode Videos* with **Missing**. A count of what is missing:

```sql
select count(*) from asset a where a."deletedAt" is null
  and not exists (select 1 from asset_file f where f."assetId" = a.id and f.type = 'preview');
```

## Deleting the old zvol, once everything needed is in Immich and checked

```sh
zfs rename hdd/vm113 hdd/vm113-delete-after-<date>     # soft delete: keep it for a few weeks
umount /mnt/vm113-ro                                    # (first)
zfs destroy hdd/vm113-delete-after-<date>              # frees ~2.3 TiB; irreversible
```

## Database

CloudNativePG cluster `immich-db` (2 instances, NVMe). Image `cloudnative-vectorchord` (Postgres 17 + VectorChord + pgvector).
The app role is not a superuser: after bumping the image run `ALTER EXTENSION vchord UPDATE;` once as the Postgres superuser
(`kubectl cnpg psql immich-db -n immich -- -d immich`).

## Next steps

- **Staging for the downloaders** (separate PR): `icloudpd` (2 accounts) and an `rclone` job for Google Drive, on their own
  disposable staging volume (storage class `hdd`, deleted when the migration is done), so they can never touch the library volume.
- **Backups**: barman object store for `immich-db` (R2) and an off-box copy of the library.
- **Public access** (phones away from home): currently LAN only.
