#!/usr/bin/env python3
"""Fetch a complete A7-A11 firmware database from IPSW Downloads API v4.

Outputs a v2.1-compatible firmwares.json that is shared by the matrix generator
and by mast3rz3ro/ifirmware_parser inside SSHRD_Script_Lite.
"""
import concurrent.futures
import json
import os
import urllib.request

DEVICES_URL = "https://api.ipsw.me/v4/devices"
DEVICE_URL = "https://api.ipsw.me/v4/device/%s?type=ipsw"
A7_A11_CPIDS = {
    0x8960, 0x7000, 0x7001, 0x8000, 0x8001, 0x8003, 0x8010, 0x8011, 0x8012, 0x8015
}


def get_json(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "Versatile-SSHRD-Actions"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    out = os.environ.get("OUT", "firmwares.json")
    devices = get_json(DEVICES_URL)
    targets = [
        d["identifier"]
        for d in devices
        if d.get("identifier", "").lower().startswith(("iphone", "ipad", "ipod"))
        and d.get("cpid") in A7_A11_CPIDS
    ]
    print("A7-A11 iPhone/iPad/iPod targets:", len(targets))

    result = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(get_json, DEVICE_URL % t): t for t in targets}
        for fut in concurrent.futures.as_completed(futs):
            t = futs[fut]
            try:
                d = fut.result()
            except Exception as e:  # noqa: BLE001
                print("WARN %s: %s" % (t, e))
                continue
            result[t] = {
                "name": d.get("name", ""),
                "BoardConfig": (d.get("boardconfig") or "").upper(),
                "platform": d.get("platform", ""),
                "cpid": d.get("cpid"),
                "bdid": d.get("bdid"),
                "firmwares": d.get("firmwares", []),
            }

    with open(out, "w", encoding="utf-8") as f:
        json.dump({"devices": result, "iTunes": {"Windows": [], "Mac OS X": []}}, f)
    total = sum(len(v["firmwares"]) for v in result.values())
    print("Wrote %s: %d devices / %d firmware entries" % (out, len(result), total))


if __name__ == "__main__":
    main()
