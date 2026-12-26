# Immich - the photo library

One place for every photo: Immich on the cluster, the originals on the Proxmox ZFS dataset `hdd/photos`.
Unit: `k8s/apps/media/immich/` (Argo CD apps `immich-storage` -> `immich-db` -> `immich`). LAN URL: <https://immich.lan>.

## Layout of `hdd/photos` (one dataset, mounted on `hp` at `/hdd/photos`, uid/gid 1000)

| Directory | Who writes | Immich sees it as |
|---|---|---|
| `library/` | Immich only (uploads from the phone apps, the web UI, `immich-go`) | `/data`, read-write: the managed library, plus `thumbs/`, `encoded-video/`, `backups/` |
| `import/` | you, by hand (`rsync` from the old disks) | `/import`, **read-only** external library |
| `icloud/` | the iCloud downloader (`icloudpd`) | `/icloud`, **read-only** external library |
| `google/` | the Google Drive / Takeout downloader (`rclone`) | `/google`, **read-only** external library |

Everything is one ReadWriteMany claim `photos` (namespace `immich`); each consumer mounts its own subdirectory. The downloaders are
separate workloads that mount the same claim read-write on their one directory. Because Immich only reads `import/`, `icloud/` and
`google/`, a mistake in Immich cannot delete those originals; the managed `library/` is the only place Immich writes and deletes.

## Protection against losing the library (outermost first)

1. **ZFS**: `hdd/photos@baseline` carries a hold, so `zfs destroy -r hdd/photos` is refused (release it deliberately with
   `zfs release keep hdd/photos@baseline`). Scheduled snapshots (sanoid, below) keep hourly/daily/weekly/monthly history, so a photo
   deleted in Immich (trash: 30 days) or by `rm` is recoverable from `/hdd/photos/.zfs/snapshot/<name>/`.
2. **PV `Retain`**: deleting the PVC or PV objects never touches the data.
3. **Admission policy** `protect-labelled-volumes`: the PVC and PV cannot be deleted while labelled `homelab/protected=true`.
   To delete on purpose: stop self-heal on `immich-storage`, then `kubectl label pvc photos -n immich homelab/protected-`.
4. **Argo CD** never prunes or cascade-deletes them (`Prune=false,Delete=false`).

Adding and removing photos is unaffected by all of this. None of it is a backup: a second copy off the box is still to do
(the existing R2 bucket + restic, or a disk) - see "Next steps".

## Host runbook (`hp`, as root) - recorded in `docs/host-prep.md` §7

```sh
# 1. dataset (done 2026-12-26)
zfs create -o recordsize=1M -o compression=lz4 -o atime=off -o xattr=sa -o acltype=posix -o snapdir=visible hdd/photos
install -d -o 1000 -g 1000 -m 2775 /hdd/photos/{library,import,icloud,google}
zfs snapshot hdd/photos@baseline && zfs hold keep hdd/photos@baseline

# 2. NFS export, NFSv4 only, workers only, every client squashed to uid/gid 1000
apt install nfs-kernel-server sanoid
printf '[nfsd]\nvers2=n\nvers3=n\nvers4=y\n' > /etc/nfs.conf.d/homelab.conf
cat > /etc/exports.d/photos.exports <<'EOT'
/hdd/photos 10.10.4.12(rw,sync,no_subtree_check,all_squash,anonuid=1000,anongid=1000) \
            10.10.4.13(rw,sync,no_subtree_check,all_squash,anonuid=1000,anongid=1000) \
            10.10.4.17(rw,sync,no_subtree_check,all_squash,anonuid=1000,anongid=1000)
EOT
systemctl mask --now rpcbind.service rpcbind.socket   # v4 needs only TCP 2049
systemctl enable --now nfs-server && exportfs -ra && exportfs -v

# 3. scheduled snapshots (sanoid never touches @baseline: it only prunes its own autosnap_* snapshots)
cat > /etc/sanoid/sanoid.conf <<'EOT'
[hdd/photos]
        use_template = photos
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

The cluster nodes (VLAN 4, `10.10.4.0/24`) reach the host on `10.10.6.5` (VLAN 6): allow TCP 2049 from the three workers to `hp`
on the router if it filters between VLANs.

## Copy the old data in (by hand)

The old disk is the zvol `hdd/vm113` (ext4), mounted read-only at `/mnt/vm113-ro`:

```sh
rsync -aHX --info=progress2 --chown=1000:1000 /mnt/vm113-ro/Photos/ /hdd/photos/import/vm113-Photos/
rsync -aHX --info=progress2 --chown=1000:1000 "/mnt/vm113-ro/1TB_symlink/iCloud/" /hdd/photos/import/1TB-iCloud/
```
Compare before trusting a copy: `rsync -rcn --itemize-changes SRC/ DEST/` lists differences and writes nothing.
Then in Immich: Administration -> External Libraries -> add `/import/<folder>` -> scan. External files stay where they are.

## Deleting the old zvol, once everything needed is copied and compared

```sh
zfs snapshot hdd/photos@pre-vm113-delete
umount /mnt/vm113-ro
zfs rename hdd/vm113 hdd/vm113-delete-after-<date>     # soft delete: keep it for a few weeks
zfs destroy hdd/vm113-delete-after-<date>              # frees ~2.3 TiB; irreversible
```

## Database

CloudNativePG cluster `immich-db` (2 instances, NVMe). Image `cloudnative-vectorchord` (Postgres 17 + VectorChord + pgvector).
The app role is not a superuser: after bumping the image run `ALTER EXTENSION vchord UPDATE;` once as the Postgres superuser
(`kubectl cnpg psql immich-db -n immich -- -d immich`).

## Next steps

- **Downloaders** (separate PR): `icloudpd` (iCloud, needs an Apple ID app-specific setup and a 2FA re-login about every 90 days)
  and an `rclone` job for Google Drive. Google Photos has no download API for whole libraries since 2025, so the practical route is a
  scheduled Takeout export to Drive, pulled by `rclone` into `google/` and loaded with `immich-go`.
- **Backups**: barman object store for `immich-db` (R2) and an off-box copy of `hdd/photos`.
- **Public access** (phones away from home): currently LAN only.
