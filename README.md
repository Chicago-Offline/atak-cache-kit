# atak-cache-kit

Back up, inspect, merge, and redistribute the tile caches ATAK creates when you
"download" a map region in-app — so one person can download an area (say, Muir
Woods) once and every other device gets a verified copy instead of re-downloading.

One file, Python 3 stdlib only, plus `adb` for the device commands.

## Why this works

ATAK's in-app map downloads land in `/sdcard/atak/imagery/` as
`<Cache Name>.sqlite` with schema `tiles(key, provider, tile)` +
`ATAK_catalog` + `ATAK_metadata(srid)`. They carry **no device, install, or
licence binding** — the ATAK Quick Start Guide explicitly says the generated
`.sqlite` "can be copied ... and distributed to other users". The tile `key`
packing is OSMdroid-style (`key = (((z << z) + x) << z) + y`), deterministic
across devices, which makes `INSERT OR IGNORE` a correct merge primitive.

## Usage

```bash
# what caches does this device have?
./atakcache.py inventory -s <serial>

# back them all up (sha256-verified)
./atakcache.py pull -s <serial> --dest backups/

# inspect: provider, srid, tile count, zoom levels, approx coverage
./atakcache.py info backups/MuirWoods.sqlite

# merge two areas downloaded from the same provider into one cache
./atakcache.py merge -o "Marin Headlands.sqlite" MuirWoods.sqlite StinsonBeach.sqlite

# install on another device (sha256-verified), then restart ATAK
./atakcache.py push -s <other-serial> "Marin Headlands.sqlite"
```

## Rules the tool enforces or you must respect

- **Merge only caches sharing one `provider` and one `srid`** — the tool refuses
  otherwise. Mixing providers interleaves two imagery sets into one unusable map.
- **The filename is the cache name ATAK displays.** Do not install both a merged
  cache and its inputs, or coverage appears twice.
- **ATAK scans `imagery/` at startup only.** Force-stop and relaunch ATAK after
  pushing; a file landed under a running ATAK registers nothing, with no error.
  Ingest proof lives in `/sdcard/atak/Databases/layers3.sqlite` (`catalog` table).
- **Merging widens area coverage only** — it cannot add zoom levels nobody
  downloaded.
- **Check the tile provider's terms before redistributing.** USGS/NAIP and other
  public-domain sources share freely; Google and Bing tile caches may not be
  redistributed under their ToS.

## Related

- [takwerx/map-depot](https://github.com/takwerx/map-depot) — gets map data *onto*
  a device from inside ATAK; this kit is the bench-side counterpart for getting
  caches *off* and *across* devices.
- TAK data packages: these caches are valid `Mobile Imagery Cache` package content,
  so a pulled/merged cache can also be published on a TAK server as a data package.

## License

MIT — see [LICENSE](LICENSE).
