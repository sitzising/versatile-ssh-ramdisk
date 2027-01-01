#!/usr/bin/env python3
"""Fetch theapplewiki firmware decryption keys JSON for an exact build.

Writes misc/firmware_keys/<product>_<buildid>.json so ifirmware_parser uses the
local file and never relies on its fragile HTML scraping on CI runners.
"""
import html
import json
import os
import re
import subprocess
import urllib.parse

PRODUCT = os.environ["PRODUCT"]
BUILDID = os.environ["BUILDID"]
IOS = os.environ["IOS"]
OUT_DIR = os.environ.get("OUT_DIR", "misc/firmware_keys")
MAJOR = IOS.split(".")[0]


def curl(url, timeout=120):
    r = subprocess.run(
        ["curl", "-fsSL", "--retry", "2", "--max-time", str(timeout),
         "-A", "Mozilla/5.0 (compatible; VersatileBuilder/1.0)", url],
        capture_output=True, text=True, check=False,
    )
    if r.returncode != 0:
        raise RuntimeError("curl failed (%d): %s" % (r.returncode, url))
    return r.stdout


def main():
    index_url = "https://theapplewiki.com/wiki/Firmware_Keys/%s.x" % MAJOR
    page = curl(index_url)
    # Find the Keys page whose title carries both the exact BUILDID and PRODUCT.
    esc_product = re.escape(PRODUCT)
    esc_build = re.escape(BUILDID)
    pat = (
        r'<a\s+href="(/wiki/Keys:[^"]+)"[^>]*title="[^"]*'
        + esc_build + r'[^"]*\(' + esc_product + r'\)'
    )
    m = re.search(pat, page)
    if not m:
        raise SystemExit("Keys page not found for %s / %s on %s" % (PRODUCT, BUILDID, MAJOR))
    key_page_url = "https://theapplewiki.com" + html.unescape(m.group(1))

    key_page = curl(key_page_url)
    m2 = re.search(r'keypage-json-keys.{0,800}?href="([^"]+)"', key_page, re.S)
    if not m2:
        raise SystemExit("keypage-json-keys link not found on %s" % key_page_url)
    json_url = "https://theapplewiki.com" + html.unescape(m2.group(1))
    raw = curl(json_url)
    data = json.loads(raw)
    if not any("#ibec" in k for k in data) or not any("#ibss" in k for k in data):
        raise SystemExit("Keys JSON missing ibec/ibss entries: %s" % json_url)
    if BUILDID not in raw:
        raise SystemExit("Keys JSON does not contain build %s" % BUILDID)

    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, "%s_%s.json" % (PRODUCT, BUILDID))
    with open(out, "w", encoding="utf-8") as f:
        f.write(raw)
    print("Saved firmware keys: %s (%d bytes, %d keys)" % (out, len(raw), len(data)))


if __name__ == "__main__":
    main()
