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
command -v docker >/dev/null || { echo "Docker Engine is required." >&2; exit 2; }
docker compose version >/dev/null
docker compose -f "$INSTALL_DIR/compose.yaml" config --quiet

if [[ "$INSTALL_DIR" == *$'\n'* || "$INSTALL_DIR" == *'|'* ]]; then
  echo "Install path cannot contain newlines or the | character." >&2
  exit 2
fi

tmp_unit="$(mktemp)"
trap 'rm -f "$tmp_unit"' EXIT
sed "s|@GEOLINK_INSTALL_DIR@|$INSTALL_DIR|g" "$INSTALL_DIR/$UNIT_SOURCE" > "$tmp_unit"
sudo install -o root -g root -m 0644 "$tmp_unit" "$UNIT_TARGET"
sudo systemctl daemon-reload
sudo systemctl enable --now geolink-ai3.service
echo "GeoLink AI3 systemd service enabled. Check: systemctl status geolink-ai3.service"
