# Valhalla tiles

Routing tiles are generated at deploy time, not committed. Build them with:

```bash
scripts/build_valhalla_tiles.sh
```

Geofabrik has no state-level extracts for India: `northern-zone` contains
Himachal Pradesh but not Uttarakhand, while `central-zone` contains Uttarakhand
but not Himachal Pradesh. The script therefore downloads both zone PBFs by
default (or pass `PBF_URLS=...` for a custom two-state extract) into this
directory and runs the Valhalla Docker image to produce
`valhalla_tiles.tar` / `valhalla_tiles/`. `docker-compose.yml` mounts this
directory as `/custom_files` for the `valhalla` service.

For local development without tiles, set `ROUTING_PROVIDER=estimated` in `.env`
(offline straight-line fallback; legs are flagged `estimated`). The deployed
stack defaults to `valhalla`.
