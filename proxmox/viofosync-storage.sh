#!/usr/bin/env bash
# Put a viofosync container's recordings on an NFS share.
#
# Run on the Proxmox host. Add the share first under Datacenter -> Storage ->
# Add -> NFS; this script then bind-mounts a folder on it over the
# container's /var/lib/viofosync/recordings and checks the app can write
# there. It's for exports that squash users (Synology: "Map all users to
# admin"), so no UID mapping is needed. Config and the database stay on the
# container's own disk.
#
#   viofosync-storage.sh [-c CTID] [-s STORAGE] [-d FOLDER] [-y]
#
# Anything not given on the command line is asked for in a menu.
set -euo pipefail

RECORDINGS_MP=/var/lib/viofosync/recordings
STORAGE_CFG="${STORAGE_CFG:-/etc/pve/storage.cfg}"

usage() {
  cat <<EOF
Usage: viofosync-storage.sh [-c CTID] [-s STORAGE] [-d FOLDER] [-y]

Bind-mount a folder on a Proxmox NFS storage over a viofosync container's
recordings folder ($RECORDINGS_MP).

  -c CTID     container ID (default: pick from a menu)
  -s STORAGE  NFS storage ID from 'pvesm status' (default: pick from a menu)
  -d FOLDER   folder on the share, created if missing (default: viofosync)
  -y          don't ask; -c and -s are then required
EOF
}

die() {
  echo "error: $*" >&2
  exit 1
}

require_root() {
  [[ $EUID -eq 0 ]] || die "run this as root on the Proxmox host"
  if ! command -v pct >/dev/null || ! command -v pvesm >/dev/null; then
    die "pct and pvesm not found: run this on the Proxmox host"
  fi
}

# "<vmid> <status> <name>" per container.
list_cts() {
  pct list | awk 'NR > 1 { print $1, $2, $NF }'
}

# IDs of active NFS storages.
nfs_storages() {
  pvesm status | awk 'NR > 1 && $2 == "nfs" && $3 == "active" { print $1 }'
}

# Where Proxmox mounts a storage: its 'path' in storage.cfg, else /mnt/pve/<id>.
storage_path() {
  local p
  p=$(awk -v id="$1" '
    /^[a-z]+:[ \t]/ { cur = $2; next }
    cur == id && $1 == "path" { print $2; exit }
  ' "$STORAGE_CFG" 2>/dev/null || true)
  echo "${p:-/mnt/pve/$1}"
}

# The mpN key already mounted on the recordings folder, if any.
recordings_mp_key() {
  pct config "$1" | awk -F': ' -v target="mp=$RECORDINGS_MP" '
    $1 ~ /^mp[0-9]+$/ {
      n = split($2, opts, ",")
      for (i = 2; i <= n; i++) if (opts[i] == target) { print $1; exit }
    }
  '
}

# The first unused mpN key.
free_mp_key() {
  local used i
  used=$(pct config "$1" | awk -F: '/^mp[0-9]+:/ { print $1 }')
  for i in $(seq 0 255); do
    if ! grep -qx "mp$i" <<<"$used"; then
      echo "mp$i"
      return
    fi
  done
  die "container $1 has no free mount point slots"
}

valid_folder() {
  [[ $1 =~ ^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$ && $1 != *..* ]]
}

ct_status() {
  pct status "$1" | awk '{ print $2 }'
}

need_whiptail() {
  command -v whiptail >/dev/null || die "whiptail not found: pass $1 instead"
}

choose_ct() {
  need_whiptail "-c CTID"
  local items=() vmid status name default=""
  while read -r vmid status name; do
    items+=("$vmid" "$name ($status)")
    [[ $name == viofosync* && -z $default ]] && default=$vmid
  done < <(list_cts)
  [[ ${#items[@]} -gt 0 ]] || die "no containers found"
  whiptail --title "viofosync storage" --default-item "${default:-${items[0]}}" \
    --menu "Which container runs viofosync?" 20 70 10 "${items[@]}" 3>&1 1>&2 2>&3
}

choose_storage() {
  need_whiptail "-s STORAGE"
  local items=() id
  while read -r id; do
    items+=("$id" "$(storage_path "$id")")
  done < <(nfs_storages)
  [[ ${#items[@]} -gt 0 ]] ||
    die "no active NFS storage: add the share under Datacenter -> Storage -> Add -> NFS first"
  whiptail --title "viofosync storage" \
    --menu "Which NFS share should hold the recordings?" 20 70 10 "${items[@]}" 3>&1 1>&2 2>&3
}

ask_folder() {
  need_whiptail "-d FOLDER"
  whiptail --title "viofosync storage" \
    --inputbox "Folder on the share for the recordings (created if missing):" 10 70 viofosync 3>&1 1>&2 2>&3
}

confirm() {
  need_whiptail "-y"
  whiptail --title "viofosync storage" --yesno "$1" 16 74
}

# Runs as the app's user inside the container, so it tests what the app sees.
write_test() {
  # shellcheck disable=SC2016  # $1 expands in the container's sh, not here
  pct exec "$1" -- runuser -u viofosync -- \
    sh -c 'f="$1/.viofosync-write-test" && touch "$f" && rm "$f"' sh "$RECORDINGS_MP"
}

main() {
  local ctid="" storage="" folder="" yes=0 opt
  while getopts ":c:s:d:yh" opt; do
    case $opt in
      c) ctid=$OPTARG ;;
      s) storage=$OPTARG ;;
      d) folder=$OPTARG ;;
      y) yes=1 ;;
      h) usage; exit 0 ;;
      *) usage >&2; exit 2 ;;
    esac
  done

  require_root

  if [[ -z $ctid ]]; then
    [[ $yes -eq 0 ]] || die "-y needs -c CTID"
    ctid=$(choose_ct) || exit 1
  fi
  pct config "$ctid" >/dev/null 2>&1 || die "no container $ctid"

  if [[ -z $storage ]]; then
    [[ $yes -eq 0 ]] || die "-y needs -s STORAGE"
    storage=$(choose_storage) || exit 1
  fi
  grep -qx -- "$storage" <<<"$(nfs_storages)" ||
    die "$storage isn't an active NFS storage (see 'pvesm status')"

  if [[ -z $folder ]]; then
    if [[ $yes -eq 1 ]]; then folder=viofosync; else folder=$(ask_folder) || exit 1; fi
  fi
  valid_folder "$folder" || die "folder must be a relative path of letters, digits, '.', '_' and '-'"

  local base host_dir status key
  base=$(storage_path "$storage")
  mountpoint -q "$base" || die "$base isn't mounted: check the storage in the Proxmox UI"
  host_dir="$base/$folder"
  status=$(ct_status "$ctid")
  key=$(recordings_mp_key "$ctid")

  local summary="Container $ctid: $RECORDINGS_MP
will show $host_dir (storage $storage).
"
  if [[ -z $key ]]; then
    key=$(free_mp_key "$ctid")
    if [[ $status == running && -n $(pct exec "$ctid" -- \
      find "$RECORDINGS_MP" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null) ]]; then
      summary+="
Recordings already in the container stay on its own disk, hidden
under the share, until you move them across.
"
    fi
  else
    summary+="
This replaces the existing mount ($key).
"
  fi
  [[ $status == running ]] && summary+="
The container will be rebooted.
"

  if [[ $yes -eq 0 ]]; then
    confirm "${summary}
Continue?" || exit 1
  else
    printf '%s\n' "$summary"
  fi

  mkdir -p "$host_dir"
  pct set "$ctid" "-$key" "$host_dir,mp=$RECORDINGS_MP"
  echo "Set $key: $host_dir -> $RECORDINGS_MP"

  if [[ $status != running ]]; then
    echo "Container $ctid is stopped; start it and the share is mounted."
    return
  fi

  echo "Rebooting container $ctid..."
  pct reboot "$ctid"
  local _
  for _ in $(seq 30); do
    pct exec "$ctid" -- true 2>/dev/null && break
    sleep 2
  done

  if write_test "$ctid"; then
    echo "Done: viofosync can write to $host_dir."
  else
    die "the viofosync user can't write to $host_dir. Check the NFS export
squashes users: in Synology DSM, Shared Folder -> Edit -> NFS Permissions ->
Squash: 'Map all users to admin', with Read/Write for this host."
  fi
}

# Run main when executed (also via bash -c "$(curl ...)"), not when sourced.
if [[ "${BASH_SOURCE[0]:-$0}" == "$0" ]]; then
  main "$@"
fi
