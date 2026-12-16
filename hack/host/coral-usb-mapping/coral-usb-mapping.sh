#!/bin/sh
# Point a Proxmox USB resource mapping at a USB device as it is RIGHT NOW (id and port).
#
# Why: the Google Coral USB Accelerator is 1a6e:089a until its firmware is loaded and 18d1:9302 after, and it flips back
# whenever it is reset or replugged. A mapping pins ONE id, and Proxmox refuses to start the VM when the device behind
# the port has the other one ("USB Mapping invalid ... 'id' does not match"). Proxmox allows a single mapping entry per
# node, so the entry has to follow the device. The udev rule (99-coral-usb-mapping.rules) runs this on every
# (re-)enumeration, and the service runs it at boot.
#
# usage: coral-usb-mapping <mapping-id> <vendor:product> [<vendor:product> ...]
# env (tests): SYSFS_USB, PVESH, NODE, LOCKFILE
set -eu

mapping=${1:?usage: coral-usb-mapping <mapping-id> <vendor:product>...}
shift
[ "$#" -gt 0 ] || { echo "usage: coral-usb-mapping <mapping-id> <vendor:product>..." >&2; exit 2; }

sysfs=${SYSFS_USB:-/sys/bus/usb/devices}
pvesh=${PVESH:-pvesh}
node=${NODE:-$(hostname)}
lockfile=${LOCKFILE:-/run/coral-usb-mapping.lock}

log() { logger -t coral-usb-mapping -- "$*" 2>/dev/null || echo "coral-usb-mapping: $*" >&2; }

# one run at a time (a flip produces a remove+add event pair)
exec 9>"$lockfile"
if command -v flock >/dev/null 2>&1; then flock 9; fi  # util-linux: always on the Proxmox host

count=0
port=""
dev=""
for d in "$sysfs"/[0-9]*-[0-9]*; do
  # interface entries (2-1:1.0) have no idVendor; so does the glob when nothing matches
  [ -r "$d/idVendor" ] && [ -r "$d/idProduct" ] || continue
  id="$(cat "$d/idVendor"):$(cat "$d/idProduct")"
  for want in "$@"; do
    if [ "$id" = "$want" ]; then
      count=$((count + 1))
      port=${d##*/}
      dev=$id
    fi
  done
done

if [ "$count" -ne 1 ]; then
  # unplugged (or mid re-enumeration): leave the mapping alone, the next event fixes it
  log "$mapping: expected exactly one of $* attached, found $count; leaving the mapping as is"
  exit 0
fi

map="node=$node,id=$dev,path=$port"
if current=$("$pvesh" get "/cluster/mapping/usb/$mapping" --output-format json 2>/dev/null); then
  # Proxmox stores the properties in its own order, so match them one by one (single-node entry)
  if printf '%s' "$current" | grep -qF "node=$node" \
    && printf '%s' "$current" | grep -qF "id=$dev" \
    && printf '%s' "$current" | grep -qF "path=$port"; then
    log "$mapping already points at $dev in port $port"
    exit 0
  fi
  log "$mapping -> $dev in port $port"
  "$pvesh" set "/cluster/mapping/usb/$mapping" --map "$map"
else
  log "$mapping created: $dev in port $port"
  "$pvesh" create /cluster/mapping/usb --id "$mapping" --map "$map"
fi
