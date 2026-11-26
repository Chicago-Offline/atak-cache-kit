#!/usr/bin/env python3
"""atakcache - back up, inspect, merge, and redistribute ATAK downloaded tile caches.

ATAK's in-app "download map region" writes <Cache Name>.sqlite into
/sdcard/atak/imagery/ with schema:

    tiles(key INTEGER PRIMARY KEY, provider TEXT, tile BLOB)
    ATAK_catalog(key, access, expiration, size)
    ATAK_metadata(key, value)   -- one row: srid

Caches carry no device/install/licence binding, so they copy between devices
and just work after an ATAK restart. Key packing is OSMdroid-style:

    key = (((z << z) + x) << z) + y

which is deterministic across devices, making INSERT OR IGNORE a correct
merge primitive for caches that share one provider and one srid.
"""
import argparse
import hashlib
import math
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys

IMAGERY_DIR = "/sdcard/atak/imagery"
TAKWERX_ADB = os.path.expanduser("~/.takwerx/tools/scrcpy/adb")


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            if unit == "B":
                return str(int(n)) + " B"
            return f"{n:.1f} {unit}"
        n /= 1024.0


def find_adb(explicit=None):
    for c in (explicit, os.environ.get("ADB"), shutil.which("adb"), TAKWERX_ADB):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    sys.exit("adb not found: pass --adb, set ADB in the environment, or install platform-tools")


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def pick_serial(adb, serial):
    out = run([adb, "devices"]).stdout
    devs = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devs.append(parts[0])
    if serial:
        if serial not in devs:
            sys.exit("serial " + serial + " not connected; adb sees: " + (", ".join(devs) or "none"))
        return serial
    if len(devs) == 1:
        return devs[0]
    sys.exit("need -s SERIAL; connected devices: " + (", ".join(devs) or "none"))


def adb_shell(adb, ser, cmd):
    r = run([adb, "-s", ser, "shell", cmd])
    if r.returncode != 0:
        sys.exit("adb shell failed (" + cmd + "): " + r.stderr.strip())
    return r.stdout


def device_sha256(adb, ser, remote):
    out = adb_shell(adb, ser, "sha256sum " + shlex.quote(remote))
    return out.split()[0]


def local_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --- key packing -------------------------------------------------------------

def decode_key(key):
    """OSMdroid index -> (z, x, y), or None if it fits no zoom."""
    for z in range(32):
        if key >> (2 * z) == z:
            mask = (1 << z) - 1
            return z, (key >> z) & mask, key & mask
    return None


def zoom_key_range(z):
    """Inclusive (lo, hi) key range for every tile at zoom z."""
    lo = z << (2 * z)
    hi = (((z << z) + (1 << z) - 1) << z) + (1 << z) - 1
    return lo, hi


def tile_to_lonlat(z, x, y):
    n = 2.0 ** z
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    return lon, lat


# --- inspection --------------------------------------------------------------

def cache_info(path):
    if not os.path.isfile(path):
        sys.exit(path + ": no such file")
    con = sqlite3.connect(path)
    cur = con.cursor()
    tables = {r[0] for r in cur.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    if "tiles" not in tables:
        sys.exit(path + ": no tiles table - not an ATAK tile cache")
    providers = [r[0] for r in cur.execute("SELECT DISTINCT provider FROM tiles")]
    srid = None
    if "ATAK_metadata" in tables:
        row = cur.execute("SELECT value FROM ATAK_metadata WHERE key='srid'").fetchone()
        srid = row[0] if row else None
    total = cur.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]
    catalog = None
    if "ATAK_catalog" in tables:
        catalog = cur.execute("SELECT COUNT(*) FROM ATAK_catalog").fetchone()[0]
    zooms = {}
    for z in range(24):
        lo, hi = zoom_key_range(z)
        n = cur.execute("SELECT COUNT(*) FROM tiles WHERE key BETWEEN ? AND ?",
                        (lo, hi)).fetchone()[0]
        if n:
            zooms[z] = n
    bbox = None
    if zooms:
        zmax = max(zooms)
        lo, hi = zoom_key_range(zmax)
        xs, ys = [], []
        for (k,) in cur.execute("SELECT key FROM tiles WHERE key BETWEEN ? AND ?", (lo, hi)):
            d = decode_key(k)
            if d:
                xs.append(d[1])
                ys.append(d[2])
        if xs:
            w, n_ = tile_to_lonlat(zmax, min(xs), min(ys))
            e, s = tile_to_lonlat(zmax, max(xs) + 1, max(ys) + 1)
            bbox = (w, s, e, n_)
    con.close()
    return {"path": path, "size": os.path.getsize(path), "providers": providers,
            "srid": srid, "tiles": total, "catalog": catalog, "zooms": zooms, "bbox": bbox}


def cmd_info(args):
    for path in args.files:
        i = cache_info(path)
        print(i["path"])
        print("  size:     " + human(i["size"]))
        print("  provider: " + (", ".join(str(p) for p in i["providers"]) or "unknown"))
        print("  srid:     " + str(i["srid"]))
        cat = "" if i["catalog"] is None else "  (catalog rows: " + str(i["catalog"]) + ")"
        print("  tiles:    " + str(i["tiles"]) + cat)
        if i["zooms"]:
            print("  zooms:    " + " ".join(
                "z" + str(z) + ":" + str(n) for z, n in sorted(i["zooms"].items())))
        if i["bbox"]:
            w, s, e, n = i["bbox"]
            print(f"  coverage: {w:.4f},{s:.4f} to {e:.4f},{n:.4f} "
                  "(lon,lat; approx, from max-zoom tile extent)")
        print()


# --- device commands ---------------------------------------------------------

def cmd_inventory(args):
    adb = find_adb(args.adb)
    ser = pick_serial(adb, args.serial)
    out = adb_shell(adb, ser, "ls -1 " + IMAGERY_DIR)
    names = [l.strip() for l in out.splitlines() if l.strip()]
    caches = [n for n in names if n.endswith(".sqlite")]
    mbtiles = [n for n in names if n.endswith(".mbtiles")]
    if not caches:
        print("no .sqlite tile caches in " + IMAGERY_DIR)
    for n in caches:
        sz = adb_shell(adb, ser, "stat -c %s " + shlex.quote(IMAGERY_DIR + "/" + n)).strip()
        try:
            szh = human(int(sz))
        except ValueError:
            szh = sz
        print(szh.rjust(10) + "  " + n)
    if mbtiles:
        print("(" + str(len(mbtiles)) + " .mbtiles sideloads also present - not managed by this tool)")


def cmd_pull(args):
    adb = find_adb(args.adb)
    ser = pick_serial(adb, args.serial)
    names = args.names
    if not names:
        out = adb_shell(adb, ser, "ls -1 " + IMAGERY_DIR)
        names = [l.strip() for l in out.splitlines() if l.strip().endswith(".sqlite")]
    if not names:
        sys.exit("nothing to pull: no .sqlite tile caches in " + IMAGERY_DIR)
    os.makedirs(args.dest, exist_ok=True)
    for name in names:
        remote = IMAGERY_DIR + "/" + name
        local = os.path.join(args.dest, name)
        r = run([adb, "-s", ser, "pull", remote, local])
        if r.returncode != 0:
            sys.exit("pull failed for " + name + ": " + r.stderr.strip())
        if device_sha256(adb, ser, remote) != local_sha256(local):
            sys.exit(name + ": sha256 mismatch - delete the local copy and re-pull")
        print("OK  " + human(os.path.getsize(local)).rjust(10) + "  " + name)


def cmd_push(args):
    adb = find_adb(args.adb)
    ser = pick_serial(adb, args.serial)
    for p in args.files:
        if not os.path.isfile(p):
            sys.exit(p + ": no such file")
    need = sum(os.path.getsize(p) for p in args.files)
    print("device storage:")
    print(adb_shell(adb, ser, "df -h /sdcard").strip())
    print("pushing " + human(need) + " total")
    for path in args.files:
        name = os.path.basename(path)
        remote = IMAGERY_DIR + "/" + name
        r = run([adb, "-s", ser, "push", path, remote])
        if r.returncode != 0:
            sys.exit("push failed for " + name + ": " + r.stderr.strip())
        if device_sha256(adb, ser, remote) != local_sha256(path):
            sys.exit(name + ": sha256 mismatch on device - delete the partial file and re-push")
        print("OK  " + name)
    print("done - ATAK scans " + IMAGERY_DIR + " at startup only; "
          "force-stop and relaunch ATAK to ingest")


# --- merge -------------------------------------------------------------------

def cmd_merge(args):
    ins = [os.path.abspath(p) for p in args.inputs]
    if len(set(ins)) < 2:
        sys.exit("merge needs at least two distinct inputs")
    out = os.path.abspath(args.output)
    if os.path.exists(out):
        sys.exit(out + " exists - refusing to overwrite")
    infos = [cache_info(p) for p in ins]
    provs = set()
    for i in infos:
        provs.update(str(p) for p in i["providers"])
    srids = {str(i["srid"]) for i in infos}
    if len(provs) > 1:
        sys.exit("provider mismatch: " + ", ".join(sorted(provs)) +
                 " - merging different providers interleaves two imagery sets into one unusable map")
    if len(srids) > 1:
        sys.exit("srid mismatch: " + ", ".join(sorted(srids)) +
                 " - that needs reprojection, not a merge")
    seed = max(infos, key=lambda i: i["size"])["path"]
    others = [p for p in ins if p != seed]
    print("seed (largest input): " + seed)
    shutil.copyfile(seed, out)
    con = sqlite3.connect(out)
    for src in others:
        con.execute("ATTACH ? AS s", (src,))
        con.execute("INSERT OR IGNORE INTO tiles SELECT * FROM s.tiles")
        try:
            con.execute("INSERT OR IGNORE INTO ATAK_catalog SELECT * FROM s.ATAK_catalog")
        except sqlite3.OperationalError:
            pass
        con.commit()
        con.execute("DETACH s")
        print("merged: " + src)
    for src in ins:
        con.execute("ATTACH ? AS s", (src,))
        missing = con.execute(
            "SELECT COUNT(*) FROM s.tiles WHERE key NOT IN (SELECT key FROM tiles)"
        ).fetchone()[0]
        con.execute("DETACH s")
        if missing:
            sys.exit(src + ": " + str(missing) + " keys missing from merge output - do not ship it")
    ok = con.execute("PRAGMA integrity_check").fetchone()[0]
    if ok != "ok":
        sys.exit("integrity_check failed: " + str(ok))
    con.execute("VACUUM")
    total = con.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]
    con.close()
    print("merged " + str(len(ins)) + " caches -> " + out + ": " +
          str(total) + " tiles, " + human(os.path.getsize(out)))
    print("note: the output FILENAME is the cache name ATAK displays. Install it under the")
    print("name you want shown, and do not also install the absorbed inputs or their")
    print("coverage appears twice. Merging widens area coverage only - it cannot add zoom")
    print("levels nobody downloaded.")


# --- main --------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(
        prog="atakcache", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_adb(p):
        p.add_argument("-s", "--serial", help="adb device serial (required when several devices are attached)")
        p.add_argument("--adb", help="path to the adb binary")

    p = sub.add_parser("inventory", help="list tile caches on a device")
    add_adb(p)
    p.set_defaults(fn=cmd_inventory)

    p = sub.add_parser("pull", help="back up caches from a device, sha256-verified")
    add_adb(p)
    p.add_argument("--dest", default=".", help="local destination directory")
    p.add_argument("names", nargs="*", help="cache filenames (default: every .sqlite cache)")
    p.set_defaults(fn=cmd_pull)

    p = sub.add_parser("push", help="install caches onto a device, sha256-verified")
    add_adb(p)
    p.add_argument("files", nargs="+")
    p.set_defaults(fn=cmd_push)

    p = sub.add_parser("info", help="inspect a cache: provider, srid, zooms, coverage")
    p.add_argument("files", nargs="+")
    p.set_defaults(fn=cmd_info)

    p = sub.add_parser("merge", help="merge caches of one provider+srid into a new cache")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("inputs", nargs="+")
    p.set_defaults(fn=cmd_merge)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
