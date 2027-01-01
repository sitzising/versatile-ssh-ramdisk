#!/usr/bin/env python3
"""Trim firmwares.json down to the exact (product, version, buildid) target.

mast3rz3ro/ifirmware_parser uses `startswith` on -s and -b, so -b 20H30 can
accidentally match 20H307. Restricting the database to one firmware makes the
selection exact without patching upstream code.
"""
import json
import os

db_path = os.environ["FIRMWARES_JSON"]
out_path = os.environ["OUT"]
product = os.environ["PRODUCT"]
version = os.environ["IOS"]
buildid = os.environ["BUILDID"]

with open(db_path, "r", encoding="utf-8") as f:
    db = json.load(f)

info = db.get("devices", {}).get(product)
if not info:
    raise SystemExit("Product not found in firmware database: %s" % product)

matches = [
    fw for fw in info.get("firmwares", [])
    if fw.get("version") == version and fw.get("buildid") == buildid
]
if not matches:
    raise SystemExit("No exact firmware for %s %s (%s)" % (product, version, buildid))

trimmed = {
    "devices": {product: dict(info, firmwares=matches)},
    "iTunes": {"Windows": [], "Mac OS X": []},
}
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(trimmed, f)
print("Exact firmware selected: %s %s (%s)" % (product, version, buildid))
