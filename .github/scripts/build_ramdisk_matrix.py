#!/usr/bin/env python3
"""Generate the A7-A11 SSH Ramdisk build matrix for GitHub Actions.

Firmware versions come from api.ipsw.me v2.1 condensed (the same database used by
mast3rz3ro/ifirmware_parser), so the matrix only contains real IPSW releases.
"""
import json
import os
import re
import sys
import urllib.request

# checkm8 CPIDs: A7, A8, A8X, A9, A9X, A10, A10X, A11
A7_A11_CPIDS = {
    0x8960,  # A7  (iPhone 5s, iPad Air, iPad mini 2/3)
    0x7000,  # A8  (iPhone 6/6+, iPad mini 4, iPod touch 6)
    0x7001,  # A8X (iPad Air 2)
    0x8000,  # A9  (iPhone 6s/6s+, iPad Pro 9.7)
    0x8001,  # A9X (iPad Pro 12.9/10.5)
    0x8003,  # A9  (iPhone SE 1)
    0x8010,  # A10 (iPhone 7/7+, iPad 6/7, iPod touch 7)
    0x8011,  # A10X (iPad Pro 10.5/12.9 gen2)
    0x8012,  # A10X Fusion (T2 bridge - excluded below)
    0x8015,  # A11 (iPhone 8/8+/X)
}
FIRMWARES_URL = "https://api.ipsw.me/v2.1/firmwares.json/condensed"


def ver_key(v):
    parts = []
    for p in str(v).split("."):
        try:
            parts.append(int(p))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def fetch_firmwares(path=None):
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    req = urllib.request.Request(FIRMWARES_URL, headers={"User-Agent": "Versatile-SSHRD-Actions"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    product_filter = os.environ.get("PRODUCT", "ALL").strip()
    ios_filter = os.environ.get("IOS", "ALL").strip()
    min_ios = os.environ.get("MIN_IOS", "12.0").strip()
    max_per_product = int(os.environ.get("MAX_PER_PRODUCT", "8") or "8")
    max_total = int(os.environ.get("MAX_TOTAL", "240") or "240")
    catalog_path = os.environ.get("CATALOG_OUT", "ramdisk_catalog.json")
    github_output = os.environ.get("GITHUB_OUTPUT", "")

    db = fetch_firmwares(os.environ.get("FIRMWARES_JSON", ""))
    devices = db.get("devices", {})
    min_key = ver_key(min_ios)

    wanted_products = None
    if product_filter and product_filter.upper() != "ALL":
        # Product names themselves contain commas (iPhone10,5), so match full
        # product tokens rather than naively splitting on commas.
        wanted_products = {
            t.lower()
            for t in re.findall(r"(?:iPhone|iPad|iPod)\d+,\d+", product_filter, flags=re.I)
        }
        if not wanted_products:
            raise SystemExit("Invalid PRODUCT filter: %r" % product_filter)
    wanted_ios = None
    if ios_filter and ios_filter.upper() != "ALL":
        wanted_ios = {v.strip() for v in ios_filter.split(",") if v.strip()}

    catalog = []
    by_product = {}
    for prod, info in sorted(devices.items()):
        low = prod.lower()
        if not low.startswith(("iphone", "ipad", "ipod")):
            continue  # exclude AppleTV / iBridge / Watch
        raw_cpid = info.get("cpid")
        try:
            cpid = int(raw_cpid, 0) if isinstance(raw_cpid, str) else int(raw_cpid)
        except (TypeError, ValueError):
            continue
        if cpid not in A7_A11_CPIDS:
            continue
        if wanted_products and low not in wanted_products:
            continue
        versions = {}
        for fw in info.get("firmwares", []):
            v = fw.get("version")
            if not v or ver_key(v) < min_key:
                continue
            if wanted_ios and v not in wanted_ios:
                continue
            versions[v] = fw.get("buildid", "")
        if not versions:
            continue
        items = [
            {
                "product": prod,
                "ios": v,
                "buildid": versions[v],
                "cpid": hex(info["cpid"]),
                "slug": prod.replace(",", "-"),
                "name": info.get("name", ""),
            }
            for v in sorted(versions, key=ver_key, reverse=True)
        ]
        by_product[prod] = items
        catalog.extend(items)

    # Round-robin across products so every model gets coverage before hitting
    # GitHub Actions' 256-entry matrix limit.
    selected = []
    if wanted_ios or len(by_product) <= max_total:
        for prod, items in by_product.items():
            selected.extend(items[:max_per_product] if not wanted_ios else items)
    else:
        queues = {p: list(items[:max_per_product]) for p, items in by_product.items()}
        while queues and len(selected) < max_total:
            for p in list(queues):
                if not queues[p]:
                    del queues[p]
                    continue
                selected.append(queues[p].pop(0))
                if len(selected) >= max_total:
                    break

    with open(catalog_path, "w", encoding="utf-8") as f:
        json.dump({"catalog": catalog, "selected": selected}, f, ensure_ascii=False, indent=2)

    matrix = json.dumps({"include": selected}, ensure_ascii=False, separators=(",", ":"))
    print("A7-A11 products:", len(by_product))
    print("Available (product,ios) combinations:", len(catalog))
    print("Selected for this run:", len(selected))
    if github_output:
        with open(github_output, "a", encoding="utf-8") as f:
            f.write("matrix=%s\n" % matrix)
            f.write("count=%d\n" % len(selected))
            f.write("catalog_total=%d\n" % len(catalog))
    else:
        print(matrix)


if __name__ == "__main__":
    main()
