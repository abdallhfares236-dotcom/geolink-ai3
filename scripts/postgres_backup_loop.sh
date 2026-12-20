#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

BACKUP_DIR="${BACKUP_DIR:-/backups}"
INTERVAL="${BACKUP_INTERVAL_SECONDS:-86400}"
RETENTION="${BACKUP_RETENTION_DAYS:-14}"

[[ "$INTERVAL" =~ ^[0-9]+$ ]] && (( INTERVAL >= 3600 )) || {
  echo "BACKUP_INTERVAL_SECONDS must be an integer >= 3600" >&2
  exit 2
}
[[ "$RETENTION" =~ ^[0-9]+$ ]] && (( RETENTION >= 1 && RETENTION <= 365 )) || {
  echo "BACKUP_RETENTION_DAYS must be an integer from 1 to 365" >&2
  exit 2
}

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

while true; do
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  final="$BACKUP_DIR/geolink-$stamp.dump"
  temp="$final.tmp"
  checksum_temp="$final.sha256.tmp"
  cleanup() { rm -f "$temp" "$checksum_temp"; }
  trap cleanup EXIT

  pg_dump --format=custom --no-owner --no-acl --file="$temp"
  pg_restore --list "$temp" >/dev/null
  sha256sum "$temp" | awk '{print $1}' > "$checksum_temp"
  chmod 600 "$temp" "$checksum_temp"
  mv "$temp" "$final"
  mv "$checksum_temp" "$final.sha256"

  find "$BACKUP_DIR" -maxdepth 1 -type f -name 'geolink-*.dump' -mtime +"$RETENTION" -print0 |
    while IFS= read -r -d '' old; do rm -f "$old" "$old.sha256"; done

  trap - EXIT
  sleep "$INTERVAL"
done
