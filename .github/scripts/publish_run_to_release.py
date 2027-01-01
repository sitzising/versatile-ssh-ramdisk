#!/usr/bin/env python3
"""Archive a finished GitHub Actions run's SSH Ramdisk artifacts into a
permanent GitHub Release, streaming one asset at a time to keep local disk
usage bounded, then commit a manifest into the repository.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

REPO = 'sitzising/versatile-ssh-ramdisk'
TAG = 'A7-A11-SSH-Ramdisk'
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = os.path.join(ROOT, '.work', '_release_tmp')
ACTIONS_REPO = os.path.join(ROOT, '.work', 'actions_repo')


def gh(*args, check=True):
    cmd = ['gh'] + list(args)
    if args and args[0] in ('run', 'release', 'workflow'):
        cmd += ['--repo', REPO]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise RuntimeError('gh %s failed: %s' % (' '.join(args), p.stderr.strip()))
    return p.stdout.strip()


def artifacts_for_run(run_id):
    out = gh('api', 'repos/%s/actions/artifacts?per_page=100' % REPO,
             '--paginate',
             '--jq', r'.artifacts[] | select(.workflow_run.id == %s) | "\(.id) \(.name)"' % run_id)
    result = []
    for line in out.splitlines():
        parts = line.split(' ', 1)
        if len(parts) == 2:
            result.append((parts[0], parts[1]))
    return result


def ensure_release():
    p = subprocess.run(['gh', 'release', 'view', TAG, '--repo', REPO],
                       capture_output=True, text=True)
    if p.returncode == 0:
        return
    gh('release', 'create', TAG, '--title', 'A7-A11 SSH Ramdisk',
       '--notes', 'Permanent SSH Ramdisk builds (checkm8 + dropbear) for A7-A11 devices. '
                  'Each asset is one product + iOS version; ramdisk_manifest.json lists all published builds.')


def publish_asset(name, dest_dir):
    m = re.fullmatch(r'sshrd-(.+?)-ios-([0-9.]+)', name)
    if not m:
        return None
    slug, ios = m.group(1), m.group(2)
    base = os.path.join(dest_dir, name)
    if not os.path.isdir(base):
        # Some artifacts zip a single inner folder.
        entries = os.listdir(dest_dir)
        base = os.path.join(dest_dir, entries[0]) if len(entries) == 1 else dest_dir
    files = sorted(f for f in os.listdir(base) if os.path.isfile(os.path.join(base, f)))
    if not files:
        return None
    asset = 'SSHRD_%s_iOS_%s.zip' % (slug, ios)
    zip_path = os.path.join(TMP, asset)
    if os.path.exists(zip_path):
        os.remove(zip_path)
    # Store files under <product>_<ios>/ inside the zip.
    parent = os.path.dirname(base)
    os.makedirs(os.path.join(TMP, 'stage'), exist_ok=True)
    stage = os.path.join(TMP, 'stage', '%s_%s' % (slug.replace('-', ','), ios))
    if os.path.exists(stage):
        shutil.rmtree(stage)
    os.makedirs(stage)
    for f in files:
        shutil.copy2(os.path.join(base, f), os.path.join(stage, f))
    subprocess.run(['zip', '-q', '-r', zip_path, os.path.basename(stage)],
                   cwd=os.path.dirname(stage), check=True)
    shutil.rmtree(stage)
    for attempt in range(1, 4):
        p = subprocess.run(['gh', 'release', 'upload', TAG, zip_path,
                            '--repo', REPO, '--clobber'],
                           capture_output=True, text=True)
        if p.returncode == 0:
            os.remove(zip_path)
            return asset
        print('  upload retry %d: %s' % (attempt, p.stderr.strip()[:200]), flush=True)
        time.sleep(2)
    raise RuntimeError('Failed to upload ' + asset)


def write_manifest():
    assets = []
    page = 1
    while True:
        url = 'https://api.github.com/repos/%s/releases/tags/%s/assets?per_page=100&page=%d' % (REPO, TAG, page)
        req = urllib.request.Request(url, headers={
            'Authorization': 'Bearer ' + gh('auth', 'token'),
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'Versatile-SSHRD',
        })
        with urllib.request.urlopen(req, timeout=60) as r:
            batch = json.loads(r.read().decode('utf-8'))
        if not batch:
            break
        assets.extend(batch)
        page += 1
    items = []
    for a in assets:
        m = re.fullmatch(r'SSHRD_(.+?)_iOS_([0-9.]+)\.zip', a['name'])
        if not m:
            continue
        items.append({
            'product': m.group(1).replace('-', ','),
            'ios': m.group(2),
            'asset': a['name'],
            'size': a['size'],
            'download_url': a['browser_download_url'],
        })
    items.sort(key=lambda x: (x['product'], [int(v) for v in x['ios'].split('.')]))
    manifest = {'release': 'https://github.com/%s/releases/tag/%s' % (REPO, TAG),
                'count': len(items), 'items': items}
    for target in (os.path.join(ACTIONS_REPO, 'ramdisk_manifest.json'),
                   os.path.join(ROOT, 'ramdisk_manifest.json')):
        with open(target, 'w', encoding='utf-8') as f:
            json.dump(manifest, f, indent=2)
    with open(os.path.join(ACTIONS_REPO, 'manifest.txt'), 'w', encoding='utf-8') as f:
        for e in items:
            f.write('%s iOS %s  %s  (%d bytes)\n' % (e['product'], e['ios'], e['asset'], e['size']))
    subprocess.run(['git', 'add', '-f', 'ramdisk_manifest.json', 'manifest.txt'],
                   cwd=ACTIONS_REPO, check=True)
    p = subprocess.run(['git', 'diff', '--cached', '--quiet'], cwd=ACTIONS_REPO)
    if p.returncode != 0:
        subprocess.run(['git', '-c', 'user.name=github-actions[bot]',
                        '-c', 'user.email=41898282+github-actions[bot]@users.noreply.github.com',
                        'commit', '-m', 'Update SSH Ramdisk manifest'], cwd=ACTIONS_REPO, check=True)
        subprocess.run(['git', 'push', 'origin', 'HEAD'], cwd=ACTIONS_REPO, check=True)
    return len(items)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--run-id', required=True)
    ap.add_argument('--cleanup', action='store_true')
    args = ap.parse_args()
    os.makedirs(TMP, exist_ok=True)
    ensure_release()
    arts = artifacts_for_run(args.run_id)
    builds = [(aid, name) for aid, name in arts
              if name.startswith('sshrd-') and not name.startswith('sshrd-log-')]
    print('Found %d build artifacts for run %s' % (len(builds), args.run_id), flush=True)
    ok = 0
    for idx, (aid, name) in enumerate(builds, 1):
        dest = os.path.join(TMP, 'dl')
        if os.path.exists(dest):
            shutil.rmtree(dest)
        os.makedirs(dest)
        p = subprocess.run(['gh', 'run', 'download', args.run_id, '--repo', REPO,
                            '-n', name, '-D', dest], capture_output=True, text=True)
        if p.returncode != 0:
            print('[%d/%d] download failed: %s: %s' % (idx, len(builds), name, p.stderr.strip()[:150]), flush=True)
            continue
        try:
            asset = publish_asset(name, dest)
            if asset:
                ok += 1
                print('[%d/%d] published %s' % (idx, len(builds), asset), flush=True)
        except Exception as e:
            print('[%d/%d] publish failed: %s: %s' % (idx, len(builds), name, e), flush=True)
        shutil.rmtree(dest, ignore_errors=True)
    print('Published %d/%d assets' % (ok, len(builds)), flush=True)
    total = write_manifest()
    print('Release %s now has %d ramdisk assets; manifest committed' % (TAG, total), flush=True)
    if args.cleanup:
        for aid, name in arts:
            subprocess.run(['gh', 'api', '-X', 'DELETE', 'repos/%s/actions/artifacts/%s' % (REPO, aid)],
                           capture_output=True, text=True)
        print('Deleted %d temporary Actions artifacts' % len(arts), flush=True)
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == '__main__':
    main()
