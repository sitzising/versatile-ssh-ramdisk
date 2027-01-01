#!/usr/bin/env python3
"""Generate a pzb-compatible file listing for an exact IPSW URL.

Upstream ifirmware_parser.sh gets this listing with `pzb -l <ipsw_url>`, then
hardcodes `ramdisk_file = 3rd .dmg`. On iOS 16.1+ ZIP64 IPSWs this breaks twice:
  1. pzb -l can omit .dmg entries -> ramdisk_file empty -> img4/hdiutil errors.
  2. The 3rd .dmg by ZIP order may be Cryptex1/SystemOS (2.7 GB), not the
     RestoreRamDisk (107 MB), so the build downloads/converts the wrong image.

This script reads the remote ZIP central directory (ZIP64-aware) via HTTP Range,
inspects BuildManifest.plist to find the exact RestoreRamDisk for the target
BoardConfig, and writes the pzb -l format with that RestoreRamDisk placed 3rd
among the .dmg entries so upstream's `sed -n 3p` selects it:
    <compressedSize> f <filename>
"""
import json
import os
import plistlib
import struct
import urllib.request
import zlib

PRODUCT = os.environ["PRODUCT"]
BUILDID = os.environ["BUILDID"]
FIRMWARES_JSON = os.environ.get("FIRMWARES_JSON", "firmwares.json")
OUT = os.environ.get("OUT", "")
TAIL = 65536


def fetch_range(url, start, end, timeout=180):
    req = urllib.request.Request(url, headers={"Range": "bytes=%d-%d" % (start, end)})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    if len(data) != end - start + 1:
        raise RuntimeError("short range read: got %d, want %d" % (len(data), end - start + 1))
    return data


def zip64_extra(extra, header_id):
    pos = 0
    while pos + 4 <= len(extra):
        hid, size = struct.unpack_from("<HH", extra, pos)
        body = extra[pos + 4:pos + 4 + size]
        if hid == header_id:
            return body
        pos += 4 + size
    return b""


def list_zip(url):
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=60) as r:
        total = int(r.headers["Content-Length"])
    tail = min(TAIL, total)
    tail_data = fetch_range(url, total - tail, total - 1, timeout=120)

    eocd = tail_data.rfind(b"PK\x05\x06")
    if eocd < 0:
        raise RuntimeError("ZIP EOCD not found")
    cd_size, cd_off = struct.unpack_from("<II", tail_data, eocd + 12)

    locator = tail_data.find(b"PK\x06\x07", max(0, eocd - 100), eocd)
    if cd_off == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
        if locator < 0:
            raise RuntimeError("ZIP64 locator not found")
        z64_off = struct.unpack_from("<Q", tail_data, locator + 8)[0]
        z64 = tail_data[z64_off - (total - tail):z64_off - (total - tail) + 56]
        if z64[:4] != b"PK\x06\x06":
            raise RuntimeError("ZIP64 EOCD not found")
        cd_size, cd_off = struct.unpack_from("<QQ", z64, 40)

    cd = fetch_range(url, cd_off, cd_off + cd_size - 1, timeout=240)
    entries = []
    pos = 0
    while pos + 46 <= len(cd) and cd[pos:pos + 4] == b"PK\x01\x02":
        method = struct.unpack_from("<H", cd, pos + 10)[0]
        csize, usize = struct.unpack_from("<II", cd, pos + 20)
        nlen, elen, clen = struct.unpack_from("<HHH", cd, pos + 28)
        lho = struct.unpack_from("<I", cd, pos + 42)[0]
        name = cd[pos + 46:pos + 46 + nlen].decode("utf-8", "ignore")
        extra = cd[pos + 46 + nlen:pos + 46 + nlen + elen]
        if csize == 0xFFFFFFFF or usize == 0xFFFFFFFF or lho == 0xFFFFFFFF:
            z64 = zip64_extra(extra, 0x0001)
            if csize == 0xFFFFFFFF and len(z64) >= 8:
                csize = struct.unpack_from("<Q", z64, 0)[0]
            if usize == 0xFFFFFFFF and len(z64) >= 16:
                usize = struct.unpack_from("<Q", z64, 8)[0]
            if lho == 0xFFFFFFFF and len(z64) >= 24:
                lho = struct.unpack_from("<Q", z64, 16)[0]
        if not name.endswith("/"):
            entries.append({"name": name, "csize": csize, "usize": usize,
                            "method": method, "lho": lho})
        pos += 46 + nlen + elen + clen
    if not entries:
        raise RuntimeError("ZIP central directory parsed 0 files")
    return entries


def read_entry(url, entries, wanted):
    e = next((x for x in entries if x["name"] == wanted), None)
    if e is None:
        raise RuntimeError("Entry not found in IPSW: %s" % wanted)
    lh = fetch_range(url, e["lho"], e["lho"] + 30, timeout=60)
    if lh[:4] != b"PK\x03\x04":
        raise RuntimeError("Bad local header for %s" % wanted)
    nlen, elen = struct.unpack_from("<HH", lh, 26)
    start = e["lho"] + 30 + nlen + elen
    comp = fetch_range(url, start, start + e["csize"] - 1, timeout=240)
    raw = zlib.decompress(comp, -15) if e["method"] == 8 else comp
    return raw


def select_restore_ramdisk(url, entries, board_config):
    bm = plistlib.loads(read_entry(url, entries, "BuildManifest.plist"))
    board = (board_config or "").lower()
    chosen = None
    for ident in bm.get("BuildIdentities", []):
        info = ident.get("Info", {})
        if board and str(info.get("DeviceClass", "")).lower() != board:
            continue
        manifest = ident.get("Manifest", {})
        rd = manifest.get("RestoreRamDisk", {}).get("Info", {}).get("Path")
        if not rd:
            continue
        if chosen is None:
            chosen = rd
        if "Erase" in str(info.get("Variant", "")):
            return rd
    if not chosen:
        raise RuntimeError("RestoreRamDisk not found in BuildManifest.plist for %s" % board)
    return chosen


def select_kernelcache(url, entries, board_config):
    """Exact KernelCache path for the target BoardConfig from BuildManifest."""
    bm = plistlib.loads(read_entry(url, entries, "BuildManifest.plist"))
    board = (board_config or "").lower()
    for ident in bm.get("BuildIdentities", []):
        info = ident.get("Info", {})
        if board and str(info.get("DeviceClass", "")).lower() != board:
            continue
        kc = ident.get("Manifest", {}).get("KernelCache", {}).get("Info", {}).get("Path")
        if kc:
            return kc
    # Fallback: any KernelCache path listed in BuildManifest
    for ident in bm.get("BuildIdentities", []):
        kc = ident.get("Manifest", {}).get("KernelCache", {}).get("Info", {}).get("Path")
        if kc:
            return kc
    return None


def main():
    with open(FIRMWARES_JSON, "r", encoding="utf-8") as f:
        db = json.load(f)
    device = db["devices"][PRODUCT]
    fw = next((item for item in device["firmwares"]
               if str(item.get("buildid", "")).upper() == BUILDID.upper()), None)
    if fw is None:
        raise SystemExit("Firmware %s / %s not found in %s" % (PRODUCT, BUILDID, FIRMWARES_JSON))
    url = fw["url"]
    entries = list_zip(url)
    dmgs = [e for e in entries if e["name"].endswith(".dmg")]
    if not dmgs:
        raise SystemExit("No .dmg entries in IPSW: %s" % url)

    ramdisk = select_restore_ramdisk(url, entries, device.get("BoardConfig", ""))
    if ramdisk not in [e["name"] for e in dmgs]:
        raise SystemExit("Selected RestoreRamDisk %s not in IPSW .dmg entries" % ramdisk)

    # Upstream parser requires exactly 5 .dmg entries and picks the 3rd one.
    # Put the exact RestoreRamDisk at index 2 among the .dmg lines.
    others = [e for e in dmgs if e["name"] != ramdisk]
    ordered_dmgs = others[:2] + [next(e for e in dmgs if e["name"] == ramdisk)] + others[2:]
    ordered = [e for e in entries if not e["name"].endswith(".dmg")] + ordered_dmgs

    out = OUT or ("misc/firmware_keys/%s_%s.log" % (PRODUCT, BUILDID))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    # Match pzb -l output: "<compressedSize> f <filename>".
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        for e in ordered:
            f.write("%d f %s\n" % (e["csize"], e["name"]))
    print("Wrote %s (%d files, %d dmg): %s" %
          (out, len(ordered), len(ordered_dmgs), ", ".join(e["name"] for e in ordered_dmgs)))
    print("Exact RestoreRamDisk (3rd .dmg, selected by upstream): %s" % ramdisk)
    trustcache = "Firmware/%s.trustcache" % ramdisk
    print("Trustcache present: %s" % any(e["name"] == trustcache for e in entries))
    # Old IPSWs bundle multiple kernelcache.release.* files; upstream's
    # digit-prefix grep truncates names (ipad6f -> ipad6). Write the exact
    # BuildManifest KernelCache path as a sidecar consumed by the engine patch.
    kernelcache = select_kernelcache(url, entries, device.get("BoardConfig", ""))
    if kernelcache and kernelcache in [e["name"] for e in entries]:
        with open(out + ".kernelcache", "w", encoding="utf-8", newline="\n") as f:
            f.write(kernelcache + "\n")
        print("Exact KernelCache: %s" % kernelcache)


if __name__ == "__main__":
    main()
