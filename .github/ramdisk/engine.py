#!/usr/bin/env python3
"""Cross-version SSH Ramdisk build engine (A7-A11 x iOS 12-16).

One engine driven by two orthogonal profile sets:
  profiles/chips/A7.json .. A11.json       -> CPID, boardconfig, patcher quirks
  profiles/systems/ios12.json .. ios16.json -> HFS+/APFS, patcher, hdiutil rules

No per-iOS-version build program is required: adding an iOS major means adding
one system profile, and adding a chip means adding one chip profile.
"""
import argparse
import copy
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
CHIPS = {
    p.stem: json.loads(p.read_text(encoding="utf-8"))
    for p in sorted((ROOT / "profiles" / "chips").glob("*.json"))
}
SYSTEMS = {
    int(p.stem.replace("ios", "")): json.loads(p.read_text(encoding="utf-8"))
    for p in sorted((ROOT / "profiles" / "systems").glob("*.json"))
}
CPID_TO_CHIP = {
    cpid: chip for chip, cfg in CHIPS.items() for cpid in cfg["cpids"]
}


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


def chip_for_cpid(raw):
    try:
        val = int(raw, 0) if isinstance(raw, str) else int(raw)
    except (TypeError, ValueError):
        return None
    return CPID_TO_CHIP.get("0x%x" % val)


def resolve(chip, ios):
    """Merge chip profile + system profile into one effective build config."""
    if chip not in CHIPS:
        raise SystemExit("Unknown chip %r (expected %s)" % (chip, ", ".join(CHIPS)))
    major = int(str(ios).split(".")[0])
    if major not in SYSTEMS:
        raise SystemExit("Unsupported iOS major %r (expected %s)" % (major, sorted(SYSTEMS)))
    c, s = copy.deepcopy(CHIPS[chip]), copy.deepcopy(SYSTEMS[major])
    # System profile sets the default patcher unless the chip pins one.
    if c.get("iboot_patcher") in (None, "auto"):
        c["iboot_patcher"] = s["iboot_patcher"]
    patchers = []
    for p in [c["iboot_patcher"]] + c.get("fallback_patchers", []) + s.get("fallback_patchers", []):
        if p not in patchers:
            patchers.append(p)
    fmt = s["ramdisk_format"]
    if "apfs_split_version" in s:
        fmt = "HFS+" if ver_key(ios) < ver_key(s["apfs_split_version"]) else "APFS"
    return {
        "chip": chip,
        "cpids": c["cpids"],
        "arch": c["arch"],
        "ios": ios,
        "major": major,
        "ramdisk_format": fmt,
        "apfs_repack": bool(s["apfs_repack"] and fmt == "APFS"),
        "hdiutil": s.get("hdiutil", {}),
        "ramdisk_dmg_index": s["ramdisk_dmg_index"],
        "boot_args": c.get("boot_args") or s["boot_args"],
        "boardconfig_prefix_len": c.get("boardconfig_prefix_len", 3),
        "multi_board_products": c.get("multi_board_products", []),
        "patchers": patchers,
        "patches": sorted(set(s.get("patches", []))),
        "key_source": s.get("key_source", "theapplewiki"),
        "notes": c.get("notes", []) + s.get("notes", []),
    }


def cmd_resolve(args):
    print(json.dumps(resolve(args.chip, args.ios), ensure_ascii=False, indent=2))


def cmd_plan(args):
    db_path = args.firmwares_json
    if db_path and os.path.isfile(db_path):
        db = json.loads(Path(db_path).read_text(encoding="utf-8"))
    else:
        import urllib.request
        req = urllib.request.Request(CONFIG["firmware_db"], headers={"User-Agent": "Versatile-SSHRD"})
        with urllib.request.urlopen(req, timeout=90) as r:
            db = json.loads(r.read().decode("utf-8"))

    filt_products = None
    if args.product and args.product.upper() != "ALL":
        filt_products = {
            t.lower() for t in re.findall(r"(?:iPhone|iPad|iPod)\d+,\d+", args.product, re.I)
        }
        if not filt_products:
            raise SystemExit("Invalid --product filter: %r" % args.product)
    filt_ios = None
    if args.ios and args.ios.upper() != "ALL":
        if args.ios.upper().startswith("IOS"):
            filt_major = int(re.sub(r"\D", "", args.ios))
            filt_ios = None
        else:
            filt_major = None
            filt_ios = {v.strip() for v in args.ios.split(",") if v.strip()}
    else:
        filt_major = None
    if args.major and args.major.upper() != "ALL":
        filt_major = int(re.sub(r"\D", "", args.major))

    exact_pairs = set()
    if args.pairs:
        # Product names themselves contain commas (iPad6,11), so parse pairs
        # with a regex instead of splitting on comma.
        for pr, v in re.findall(r"((?:iPhone|iPad|iPod)\d+,\d+):([0-9.]+)", args.pairs, re.I):
            exact_pairs.add((pr, v))
        if not exact_pairs:
            raise SystemExit("Invalid --pairs: %r" % args.pairs)
        filt_products = filt_ios = filt_major = None

    min_key = ver_key(args.min_ios)
    by_product = {}
    catalog = []
    for prod, info in sorted(db.get("devices", {}).items()):
        low = prod.lower()
        if not low.startswith(("iphone", "ipad", "ipod")):
            continue
        chip = chip_for_cpid(info.get("cpid"))
        if not chip or (args.chip.upper() != "ALL" and chip != args.chip):
            continue
        if filt_products and low not in filt_products:
            continue
        versions = {}
        for fw in info.get("firmwares", []):
            v = fw.get("version")
            if not v or ver_key(v) < min_key:
                continue
            major = int(v.split(".")[0])
            if major not in SYSTEMS:
                continue
            if filt_major and major != filt_major:
                continue
            if filt_ios and v not in filt_ios:
                continue
            versions[v] = fw.get("buildid", "")
        if not versions:
            continue
        items = [
            {
                "product": prod, "ios": v, "buildid": versions[v],
                "cpid": "0x%x" % int(info["cpid"], 0) if isinstance(info["cpid"], str) else "0x%x" % int(info["cpid"]),
                "chip": chip, "major": int(v.split(".")[0]),
                "slug": prod.replace(",", "-"), "name": info.get("name", ""),
            }
            for v in sorted(versions, key=ver_key, reverse=True)
        ]
        by_product[prod] = items
        catalog.extend(items)

    # Per-product selection: round-robin across iOS major buckets so that a
    # single matrix covers all configured system profiles (iOS 12-16) instead
    # of only the newest major.
    def balanced(items, limit):
        buckets = {}
        for it in items:
            buckets.setdefault(it["major"], []).append(it)
        q = {m: list(v) for m, v in sorted(buckets.items())}
        out = []
        while len(out) < limit and any(q.values()):
            for m in sorted(q):
                if q[m]:
                    out.append(q[m].pop(0))
                    if len(out) >= limit:
                        break
        return out

    selected = []
    if exact_pairs:
        for prod, items in by_product.items():
            for it in items:
                if (prod, it["ios"]) in exact_pairs:
                    selected.append(it)
        selected = selected[:args.max_total]
    elif filt_ios:
        for items in by_product.values():
            selected.extend(items)
    else:
        queues = {p: balanced(items, args.max_per_product) for p, items in by_product.items()}
        while queues and len(selected) < args.max_total:
            for p in list(queues):
                if not queues[p]:
                    del queues[p]
                    continue
                selected.append(queues[p].pop(0))
                if len(selected) >= args.max_total:
                    break

    out = {"catalog": catalog, "selected": selected,
           "chips": sorted(set(x["chip"] for x in selected)),
           "majors": sorted(set(x["major"] for x in selected))}
    Path(args.catalog_out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("products:", len(by_product), "catalog:", len(catalog), "selected:", len(selected))
    matrix = json.dumps({"include": selected}, ensure_ascii=False, separators=(",", ":"))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write("matrix=%s\ncount=%d\ncatalog_total=%d\nmax_parallel=%d\n" % (
                matrix, len(selected), len(catalog), CONFIG["max_parallel"]))
    else:
        print(matrix)


def _patch_ifirmware_parser(path, cfg):
    s = Path(path).read_text(encoding="utf-8")
    old = (
        '\tif [ "$(echo $files_list | tr \' \' \'\\n\' | grep .dmg$ | wc -l)" = "5" ]; then\n'
        '\t\tramdisk_file=$(echo $files_list | tr \' \' \'\\n\' | grep .dmg$ | sed -n 3p)\n'
        '\tfi\n'
    )
    new = (
        '\tramdisk_file=$(echo $files_list | tr \' \' \'\\n\' | grep .dmg$ | sed -n %dp)\n'
        '\tif [ -z "$ramdisk_file" ]; then echo "[e] Cannot parse ramdisk filename !"; exit 1; fi\n'
    ) % cfg["ramdisk_dmg_index"]
    if old in s:
        s = s.replace(old, new, 1)
    n = cfg["boardconfig_prefix_len"]
    s = s.replace('grep \'<string>\'"${product_model:0:2}"',
                  'grep \'<string>\'"${product_model:0:%d}"' % n)
    # Old IPSWs contain multiple kernelcache.release.* files. Upstream matches
    # by the first digit of the product name with `grep -o`, which truncates
    # e.g. kernelcache.release.ipad6f to kernelcache.release.ipad6. Prefer the
    # exact BuildManifest KernelCache path emitted by generate_firmware_filemap.py.
    start = s.find('\t\t# Parse kernelcache file\n')
    end = s.find('\t\tdevicetree_file=', start) if start >= 0 else -1
    if start >= 0 and end > start:
        kc = (
            '\t\t# Parse kernelcache file (exact BuildManifest path from profile engine)\n'
            '\t\tif [ -s "$filenames.kernelcache" ]; then\n'
            '\t\t\tkernel_file=$(head -n 1 "$filenames.kernelcache")\n'
            '\t\telse\n'
            '\t\t\tdummy_var=$(echo $files_list | tr \' \' \'\\n\' | grep -c kernelcache)\n'
            '\t\t\tif [ "$dummy_var" = \'1\' ]; then\n'
            '\t\t\t\tkernel_file=$(echo $files_list | tr \' \' \'\\n\' | grep kernelcache)\n'
            '\t\t\telif [ "$dummy_var" = \'2\' ]; then\n'
            '\t\t\t\tdummy_var=$(echo $product_name | tr \' \' \'\\n\' | grep -o [1-9] | sed -n 1p)\n'
            '\t\t\t\tif [ "$product_name" = "iPad4,4" ] || [ "$product_name" = "iPad4,5" ] || [ "$product_name" = "iPad4,6" ]; then\n'
            '\t\t\t\t\tdummy_var="b"\n'
            '\t\t\t\tfi\n'
            '\t\t\t\tkernel_file=$(echo $files_list | tr \' \' \'\\n\' | grep -o kernelcache*.*"$dummy_var" | sed -n 1p)\n'
            '\t\t\telse\n'
            '\t\t\t\techo \'[e] Cannot parse the kernel filename !\'\n'
            '\t\t\t\texit 1\n'
            '\t\t\tfi\n'
            '\t\tfi\n'
        )
        s = s[:start] + kc + s[end:]
    Path(path).write_text(s, encoding="utf-8", newline="\n")


def _patch_sshrd_lite(path, cfg):
    s = Path(path).read_text(encoding="utf-8")
    s = s.replace("hdiutil attach -mountpoint '/tmp/SSHRD' ",
                  "hdiutil attach -mountpoint '/tmp/SSHRD' -owners off -nobrowse -noautoopen ")
    s = s.replace(' -copyuid root ', ' ')
    s = s.replace('if [ "$check_ios" -ge \'150\' ] && [ "$patch_iboot_with" = \'kairos\' ]; then',
                  'if [ "$patch_iboot_with" = \'kairos\' ]; then')
    h = cfg.get("hdiutil") or {}
    if h:
        pat = (
            r"hdiutil create -size 210m[^\n]*reassigned_ramdisk\.dmg'\n"
            r"\s*hdiutil detach -force '/tmp/SSHRD'\n"
            r"\s*hdiutil attach -mountpoint '/tmp/SSHRD'[^\n]*reassigned_ramdisk\.dmg'"
        )
        repl = (
            "\t\techo '[+] Staging APFS ramdisk contents ...'\n"
            "\t\trm -rf /tmp/SSHRD_stage && mkdir -p /tmp/SSHRD_stage\n"
            "\t\tditto --noextattr --noacl --norsrc '/tmp/SSHRD'/ '/tmp/SSHRD_stage'/\n"
            "\t\techo '[+] Detaching APFS ramdisk ...'\n"
            "\t\thdiutil detach -force '/tmp/SSHRD' || true\n"
            "\t\techo '[+] Creating HFS+ ramdisk from staged contents ...'\n"
            "\t\thdiutil create -size %s -imagekey diskimage-class=CRawDiskImage -format UDZO -fs %s -layout NONE -srcfolder '/tmp/SSHRD_stage' \"$temp_folder\"'/reassigned_ramdisk.dmg'\n"
            "\t\techo '[+] Attaching HFS+ ramdisk ...'\n"
            "\t\thdiutil attach -mountpoint '/tmp/SSHRD' -owners off -nobrowse -noautoopen \"$temp_folder\"'/reassigned_ramdisk.dmg'"
        ) % (h.get("create_size", "512m"), h.get("filesystem", "HFS+"))
        s2, n = re.subn(pat, repl, s, count=1)
        if n == 0 and "Staging APFS ramdisk contents" in s:
            pass  # already patched (idempotent)
        elif n != 1:
            raise SystemExit("hdiutil create/detach/attach block not found")
        else:
            s = s2
    Path(path).write_text(s, encoding="utf-8", newline="\n")


def cmd_patch(args):
    cfg = resolve(args.chip, args.ios)
    root = Path(args.root)
    for p in ('ifirmware_parser/ifirmware_parser.sh', 'ifirmware_parser.sh'):
        f = root / p
        if f.is_file():
            _patch_ifirmware_parser(f, cfg)
    _patch_sshrd_lite(root / "sshrd_lite.sh", cfg)
    print("Patched for %s / iOS %s (%s, apfs_repack=%s, prefix=%d)" % (
        args.chip, args.ios, cfg["ramdisk_format"], cfg["apfs_repack"], cfg["boardconfig_prefix_len"]))


def cmd_prepare(args):
    cfg = resolve(args.chip, args.ios)
    env = os.environ.copy()
    env.update({"PRODUCT": args.product, "IOS": args.ios, "BUILDID": args.buildid,
                "MAJOR": str(cfg["major"]), "CHIP": args.chip})
    scripts = ROOT.parent  # .github/
    env["FIRMWARES_JSON"] = args.firmwares_json
    steps = [
        (["python3", str(scripts / "scripts" / "select_firmware.py")], {"OUT": args.out_firmwares}),
        (["python3", str(scripts / "scripts" / "fetch_firmware_keys.py")], {"OUT_DIR": args.keys_dir}),
        (["python3", str(scripts / "scripts" / "generate_firmware_filemap.py")], {"OUT": args.filemap}),
    ]
    for c, extra_env in steps:
        e = env.copy()
        e.update(extra_env)
        subprocess.run(c, env=e, check=True)


def cmd_build(args):
    cfg = resolve(args.chip, args.ios)
    root = Path(args.root)
    board = None
    if args.product in cfg["multi_board_products"]:
        db = json.loads(Path(args.firmwares_json).resolve().read_text(encoding="utf-8"))
        board = db["devices"][args.product]["BoardConfig"].lower()
    extra = ["-m", board] if board else []
    flag_for = {"kairos": "1", "iBoot64Patcher": "2"}
    for patcher in cfg["patchers"]:
        (root / "build.log").write_text("", encoding="utf-8")
        cmd = ["./sshrd_lite.sh", "-p", args.product, "-b", args.buildid,
               "-y", flag_for.get(patcher, "1")] + extra
        r = subprocess.run(cmd, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        log = r.stdout
        (root / "build.log").write_text(log, encoding="utf-8")
        print(log[-2000:], flush=True)
        if not re.search(r"^\[e\]|hdiutil: attach failed|Error init failed|assure failed", log, re.M):
            print("[+] SUCCESS %s / iOS %s / %s (patcher=%s%s)" % (
                args.product, args.ios, args.chip, patcher, (", board=" + board) if board else ""))
            return 0
        print("[!] Patch attempt failed (%s), trying next fallback" % patcher, flush=True)
    raise SystemExit("All patcher attempts failed for %s / iOS %s" % (args.product, args.ios))


def cmd_verify(args):
    root = Path(args.root)
    out = None
    for d in sorted((root / "2_ssh_ramdisk").iterdir()):
        if d.is_dir():
            out = d
            break
    if not out:
        raise SystemExit("No output directory in 2_ssh_ramdisk")
    for name in CONFIG["required_outputs"]:
        p = out / name
        if not p.is_file() or p.stat().st_size == 0:
            raise SystemExit("MISSING %s" % name)
    print("out=%s" % out)


def _fetch_release_assets(repo, tag):
    """Fetch all Release assets via GitHub REST API (paginated, token-aware)."""
    import urllib.request
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Versatile-SSHRD"}
    if token:
        headers["Authorization"] = "Bearer " + token
    base = "https://api.github.com/repos/%s" % repo

    def get(url):
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))

    rel = get("%s/releases/tags/%s" % (base, tag))
    assets, page = [], 1
    while True:
        batch = get("%s/releases/%s/assets?per_page=100&page=%d" % (base, rel["id"], page))
        if not batch:
            break
        assets.extend(batch)
        page += 1
    return assets


def cmd_manifest(args):
    if args.from_api:
        assets = _fetch_release_assets(args.repo, args.tag)
    else:
        assets = json.loads(Path(args.assets_json).read_text(encoding="utf-8"))
    items = []
    for a in assets:
        m = re.fullmatch(r"SSHRD_(.+?)_iOS_([0-9.]+)\.zip", a["name"])
        if not m:
            continue
        items.append({"product": m.group(1).replace("-", ","), "ios": m.group(2),
                      "asset": a["name"], "size": a["size"],
                      "download_url": a.get("browser_download_url") or a.get("url") or a.get("download_url")})
    items.sort(key=lambda x: (x["product"], ver_key(x["ios"])))
    manifest = {"release": "https://github.com/%s/releases/tag/%s" % (args.repo, CONFIG["release_tag"]),
                "count": len(items), "items": items}
    out = Path(args.repo_dir)
    (out / "ramdisk_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (out / "manifest.txt").write_text(
        "".join("%s iOS %s  %s  (%d bytes)\n" % (e["product"], e["ios"], e["asset"], e["size"])
                for e in items), encoding="utf-8")
    print("manifest items:", len(items), "products:", len(set(x["product"] for x in items)))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    x = sub.add_parser("resolve"); x.add_argument("--chip", required=True); x.add_argument("--ios", required=True); x.set_defaults(fn=cmd_resolve)
    x = sub.add_parser("plan")
    x.add_argument("--chip", default="ALL"); x.add_argument("--major", default="ALL")
    x.add_argument("--product", default="ALL"); x.add_argument("--ios", default="ALL")
    x.add_argument("--min-ios", default="12.0"); x.add_argument("--max-per-product", type=int, default=8)
    x.add_argument("--max-total", type=int, default=CONFIG["matrix_limit"])
    x.add_argument("--firmwares-json", default="firmwares.json")
    x.add_argument("--catalog-out", default="ramdisk_catalog.json")
    x.add_argument("--pairs", default="", help="Exact product:ios pairs, comma-separated")
    x.set_defaults(fn=cmd_plan)
    x = sub.add_parser("patch"); x.add_argument("--chip", required=True); x.add_argument("--ios", required=True)
    x.add_argument("--root", default="sshrd"); x.set_defaults(fn=cmd_patch)
    x = sub.add_parser("prepare")
    for k in ("chip", "ios", "buildid", "product", "firmwares-json", "out-firmwares", "keys-dir", "filemap"):
        x.add_argument("--" + k, required=True)
    x.set_defaults(fn=cmd_prepare)
    x = sub.add_parser("build")
    for k in ("chip", "ios", "buildid", "product", "root", "firmwares-json"):
        x.add_argument("--" + k, required=True)
    x.set_defaults(fn=cmd_build)
    x = sub.add_parser("verify"); x.add_argument("--root", default="sshrd"); x.set_defaults(fn=cmd_verify)
    x = sub.add_parser("manifest")
    for k in ("repo-dir", "repo"):
        x.add_argument("--" + k, required=True)
    x.add_argument("--tag", default=CONFIG["release_tag"])
    x.add_argument("--assets-json")
    x.add_argument("--from-api", action="store_true")
    x.set_defaults(fn=cmd_manifest)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
