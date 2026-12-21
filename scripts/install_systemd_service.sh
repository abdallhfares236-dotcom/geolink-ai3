#!/usr/bin/env bash
set -Eeuo pipefail

INSTALL_DIR="${GEOLINK_INSTALL_DIR:-$(pwd -P)}"
UNIT_SOURCE="deploy/systemd/geolink-ai3.service"
UNIT_TARGET="/etc/systemd/system/geolink-ai3.service"

[[ -f "$INSTALL_DIR/compose.yaml" ]] || {
  echo "compose.yaml not found in GEOLINK_INSTALL_DIR=$INSTALL_DIR" >&2
  exit 2
}
[[ -f "$INSTALL_DIR/.env" ]] || {
  echo ".env is required; copy .env.example and configure a strong password first." >&2
  exit 2
}
[[ -f "$INSTALL_DIR/$UNIT_SOURCE" ]] || {
  echo "Systemd unit template is missing." >&2
  exit 2
}
DOCKER_BIN="$(command -v docker)" || { echo "Docker Engine is required." >&2; exit 2; }
command -v sudo >/dev/null || { echo "sudo is required to install the systemd unit." >&2; exit 2; }
[[ "$INSTALL_DIR" == /* && "$INSTALL_DIR" =~ ^/[A-Za-z0-9._/-]+$ ]] || {
  echo "Install path must be absolute and contain only letters, digits, dot, underscore, slash, or hyphen." >&2
  exit 2
}
docker compose version >/dev/null
docker compose --project-directory "$INSTALL_DIR" -f "$INSTALL_DIR/compose.yaml" config --quiet
[[ "$DOCKER_BIN" =~ ^/[A-Za-z0-9._/-]+$ ]] || {
  echo "Docker executable path contains unsupported characters." >&2
  exit 2
}

tmp_unit="$(mktemp)"
trap 'rm -f "$tmp_unit"' EXIT
sed -e "s|@GEOLINK_INSTALL_DIR@|$INSTALL_DIR|g" \
    -e "s|@GEOLINK_DOCKER_BIN@|$DOCKER_BIN|g" \
    "$INSTALL_DIR/$UNIT_SOURCE" > "$tmp_unit"
sudo install -o root -g root -m 0644 "$tmp_unit" "$UNIT_TARGET"
sudo systemctl daemon-reload
sudo systemctl enable --now geolink-ai3.service
echo "GeoLink AI3 systemd service enabled. Check: systemctl status geolink-ai3.service"
