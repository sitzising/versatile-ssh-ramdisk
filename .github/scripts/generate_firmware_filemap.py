#!/usr/bin/env python3
"""Generate the pzb-compatible file listing for an exact IPSW URL.

Upstream ifirmware_parser.sh gets this listing with `pzb -l <ipsw_url>`, but on
large ZIP64 IPSWs (iOS 16.1+ APFS ramdisk builds) pzb can fail to report the
.dmg entries, leaving ramdisk_file empty and causing:
    [e] cannot open '1_prepare_ramdisk/<product>_<model>_<buildid>/'
    hdiutil: attach failed - No such file or directory

This script reads the remote ZIP central directory (with ZIP64 support) via HTTP
Range requests and writes exactly the pzb -l format expected by the parser:
    <compressedSize> f <filename>
"""
import json
import os
import struct
import sys
import urllib.request

PRODUCT = os.environ["PRODUCT"]
BUILDID = os.environ["BUILDID"]
FIRMWARES_JSON = os.environ.get("FIRMWARES_JSON", "firmwares.json")
OUT = os.environ.get("OUT", "")
TAIL = 65536


def fetch_range(url, start, end, timeout=120):
    req = urllib.request.Request(url, headers={"Range": "bytes=%d-%d" % (start, end)})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    if len(data) != end - start + 1:
        raise RuntimeError("short range read: got %d, want %d" % (len(data), end - start + 1))
    return data


def zip64_value(extra, header_id):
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
        if r.headers.get("Accept-Ranges") == "none":
            raise RuntimeError("server does not support HTTP Range requests")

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

    cd = fetch_range(url, cd_off, cd_off + cd_size - 1, timeout=180)
    entries = []
    pos = 0
    while pos + 46 <= len(cd) and cd[pos:pos + 4] == b"PK\x01\x02":
        csize = struct.unpack_from("<I", cd, pos + 20)[0]
        nlen, elen, clen = struct.unpack_from("<HHH", cd, pos + 28)
        name = cd[pos + 46:pos + 46 + nlen].decode("utf-8", "ignore")
        extra = cd[pos + 46 + nlen:pos + 46 + nlen + elen]
        if csize == 0xFFFFFFFF:
            z64_extra = zip64_value(extra, 0x0001)
            if len(z64_extra) >= 8:
                csize = struct.unpack_from("<Q", z64_extra, 0)[0]
        if not name.endswith("/"):
            entries.append((csize, name))
        pos += 46 + nlen + elen + clen
    if not entries:
        raise RuntimeError("ZIP central directory parsed 0 files")
    return entries


def main():
    with open(FIRMWARES_JSON, "r", encoding="utf-8") as f:
        db = json.load(f)
    fw = None
    for item in db["devices"][PRODUCT]["firmwares"]:
        if str(item.get("buildid", "")).upper() == BUILDID.upper():
            fw = item
            break
    if fw is None:
        raise SystemExit("Firmware %s / %s not found in %s" % (PRODUCT, BUILDID, FIRMWARES_JSON))
    url = fw["url"]
    entries = list_zip(url)
    dmgs = [name for _c, name in entries if name.endswith(".dmg")]
    if not dmgs:
        raise SystemExit("No .dmg entries in IPSW: %s" % url)

    out = OUT or ("misc/firmware_keys/%s_%s.log" % (PRODUCT, BUILDID))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    # Match pzb -l output: "<compressedSize> f <filename>".
    # Upstream parser uses `awk -F 'f ' '{print $2}'`, so directory lines are omitted.
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        for csize, name in entries:
            f.write("%d f %s\n" % (csize, name))
    print("Wrote %s (%d files, %d dmg): %s" % (out, len(entries), len(dmgs), ", ".join(dmgs)))
    if len(dmgs) == 5:
        print("Upstream parser will select ramdisk: %s" % dmgs[2])


if __name__ == "__main__":
    main()
