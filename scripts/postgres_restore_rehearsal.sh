#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

if [[ $# -ne 1 ]]; then
  echo "Usage: $0 /path/to/geolink-YYYYMMDDTHHMMSSZ.dump" >&2
  exit 2
fi
backup_file="$1"
[[ -f "$backup_file" ]] || { echo "Backup file does not exist" >&2; exit 2; }
checksum_file="$backup_file.sha256"
[[ -f "$checksum_file" && ! -L "$checksum_file" ]] || {
  echo "Backup SHA-256 sidecar is required and must be a regular file" >&2
  exit 1
}
expected="$(cat "$checksum_file")"
[[ "$expected" =~ ^[a-fA-F0-9]{64}$ ]] || {
  echo "Backup SHA-256 sidecar must contain exactly 64 hexadecimal characters" >&2
  exit 1
}
actual="$(sha256sum "$backup_file" | awk '{print $1}')"
[[ "$expected" == "$actual" ]] || { echo "Backup SHA-256 verification failed" >&2; exit 1; }
pg_restore --list "$backup_file" >/dev/null

restore_db="${RESTORE_DB_NAME:-geolink_restore_$(date -u +%Y%m%d%H%M%S)}"
[[ "$restore_db" =~ ^geolink_restore_[A-Za-z0-9_]+$ ]] || {
  echo "RESTORE_DB_NAME must start with geolink_restore_" >&2
  exit 2
}
[[ "$restore_db" != "${PGDATABASE:-}" ]] || {
  echo "Refusing to restore into the configured source database" >&2
  exit 2
}

createdb --maintenance-db="${PGDATABASE:-postgres}" "$restore_db"
cleanup() {
  if [[ "${KEEP_RESTORE_DB:-false}" == "true" ]]; then
    echo "Restore rehearsal database retained: $restore_db"
  else
    dropdb --maintenance-db="${PGDATABASE:-postgres}" --if-exists "$restore_db"
  fi
}
trap cleanup EXIT

pg_restore --exit-on-error --no-owner --no-acl --dbname="$restore_db" "$backup_file"
table_count="$(psql --dbname="$restore_db" -v ON_ERROR_STOP=1 -Atc \
  "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")"
[[ "$table_count" =~ ^[0-9]+$ ]] && (( table_count > 0 )) || {
  echo "Restore produced no public base tables" >&2
  exit 1
}
echo "Restore rehearsal succeeded: database=$restore_db public_tables=$table_count"
