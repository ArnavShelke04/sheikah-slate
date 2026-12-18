#!/usr/bin/env bash
# Download the smallest Geofabrik extract covering Uttarakhand & Himachal Pradesh
# and build Valhalla routing tiles under data/valhalla/.
set -euo pipefail

VALHALLA_DIR="${VALHALLA_DIR:-$(cd "$(dirname "$0")/.." && pwd)/data/valhalla}"
PBF_URL="${PBF_URL:-https://download.geofabrik.de/asia/india/northern-zone-latest.osm.pbf}"
PBF_FILE="$VALHALLA_DIR/northern-zone-latest.osm.pbf"

mkdir -p "$VALHALLA_DIR"
if [ ! -f "$PBF_FILE" ]; then
  echo "Downloading $PBF_URL -> $PBF_FILE"
  curl -fL "$PBF_URL" -o "$PBF_FILE"
fi

docker run --rm \
  -v "$VALHALLA_DIR:/custom_files" \
  -e tile_urls="" \
  -e build_tar=True \
  -e serve_tiles=False \
  ghcr.io/gis-ops/docker-valhalla/valhalla:latest

echo "Valhalla tiles built in $VALHALLA_DIR"
