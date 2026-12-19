#!/usr/bin/env bash
# Build Valhalla routing tiles for Uttarakhand & Himachal Pradesh.
#
# Geofabrik does not publish state-level extracts for India (checked
# 2026-12-18): its smallest official extracts are the five zones.
# - northern-zone contains Himachal Pradesh but NOT Uttarakhand.
# - central-zone contains Uttarakhand but NOT Himachal Pradesh.
# So no single official Geofabrik extract covers both states. This script
# downloads both zone PBFs by default; set PBF_URLS to a space-separated list
# to use a smaller custom two-state extract instead.
#
# Usage:
#   scripts/build_valhalla_tiles.sh              # download PBFs if missing, build tiles
#   PBF_URLS="https://.../custom.osm.pbf" scripts/build_valhalla_tiles.sh
#
# Output: data/valhalla/valhalla_tiles.tar (or valhalla_tiles/) consumed by the
# docker-compose valhalla service mounted at /custom_files. Tiles and PBFs are
# not committed to git.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VALHALLA_DIR="${VALHALLA_DIR:-$ROOT_DIR/data/valhalla}"
DEFAULT_PBF_URLS="https://download.geofabrik.de/asia/india/northern-zone/northern-zone-latest.osm.pbf https://download.geofabrik.de/asia/india/central-zone/central-zone-latest.osm.pbf"
PBF_URLS="${PBF_URLS:-$DEFAULT_PBF_URLS}"
VALHALLA_IMAGE="${VALHALLA_IMAGE:-ghcr.io/gis-ops/docker-valhalla/valhalla:latest}"

command -v curl >/dev/null 2>&1 || { echo "curl is required" >&2; exit 1; }
command -v docker >/dev/null 2>&1 || { echo "docker is required" >&2; exit 1; }

mkdir -p "$VALHALLA_DIR"
for url in $PBF_URLS; do
  target="$VALHALLA_DIR/$(basename "${url%%\?*}")"
  if [ ! -f "$target" ]; then
    echo "Downloading $url -> $target"
    curl -fL --retry 3 --retry-delay 2 "$url" -o "$target"
  fi
done

if ! ls "$VALHALLA_DIR"/*.osm.pbf >/dev/null 2>&1; then
  echo "ERROR: no .osm.pbf files in $VALHALLA_DIR" >&2
  exit 1
fi

echo "Building Valhalla tiles from $(ls "$VALHALLA_DIR"/*.osm.pbf | xargs -n1 basename | tr '\n' ' ') into $VALHALLA_DIR"
docker run --rm \
  -v "$VALHALLA_DIR:/custom_files" \
  -e tile_urls="" \
  -e build_tar=True \
  -e serve_tiles=False \
  "$VALHALLA_IMAGE"

if [ ! -f "$VALHALLA_DIR/valhalla_tiles.tar" ] && [ ! -d "$VALHALLA_DIR/valhalla_tiles" ]; then
  echo "ERROR: Valhalla build finished without producing tiles in $VALHALLA_DIR" >&2
  exit 1
fi

echo "Valhalla tiles built in $VALHALLA_DIR"
