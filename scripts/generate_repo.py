#!/usr/bin/env python3
"""Generate an AltStore Classic / Feather source from GitHub releases.
Python standard library only; macOS codesign and Xcode pngcrush are used.
"""
import hashlib
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import tempfile
import urllib.request
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
API = 'https://api.github.com'
PNG = b'\x89PNG\r\n\x1a\n'


def request(url, token, accept='application/vnd.github+json'):
    req = urllib.request.Request(url, headers={
        'Accept': accept, 'User-Agent': 'ipa-source-generator',
        'X-GitHub-Api-Version': '2022-11-28',
    })
    # Do not forward the credential to a redirected asset-storage host.
    req.add_unredirected_header('Authorization', 'Bearer ' + token)
    return urllib.request.urlopen(req, timeout=180)


def pages(path, token):
    page = 1
    while True:
        with request(f'{API}{path}?per_page=100&page={page}', token) as res:
            data = json.load(res)
        if not isinstance(data, list):
            raise ValueError(f'Expected a list from {path}')
        yield from data
        if len(data) < 100:
            break
        page += 1


def download(repository, asset, token, path):
    url = f"{API}/repos/{repository}/releases/assets/{asset['id']}"
    with request(url, token, 'application/octet-stream') as res, path.open('wb') as out:
        shutil.copyfileobj(res, out, 1024 * 1024)
    if path.stat().st_size != asset['size']:
        raise ValueError(f"Size mismatch for {asset['name']}")
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if asset.get('digest', '') and asset['digest'].startswith('sha256:'):
        if asset['digest'] != 'sha256:' + digest:
            raise ValueError(f"SHA-256 mismatch for {asset['name']}")
    return digest


def text(value):
    return value.strip() if isinstance(value, str) else ''


def required(info, key):
    value = text(info.get(key))
    if not value:
        raise ValueError(f'Missing {key}')
    return value


def png_details(data):
    """Read PNG dimensions and detect Apple's CgBI chunk."""
    if not data.startswith(PNG):
        raise ValueError('Not a PNG')
    pos, dims, cgbi = 8, None, False
    while pos + 12 <= len(data):
        n, kind = struct.unpack_from('>I4s', data, pos)
        if pos + n + 12 > len(data):
            raise ValueError('Truncated PNG')
        body = data[pos + 8:pos + 8 + n]
        if kind == b'CgBI':
            cgbi = True
        elif kind == b'IHDR' and n == 13:
            dims = struct.unpack_from('>II', body)
        elif kind == b'IEND':
            if dims and all(dims):
                return *dims, cgbi
            break
        pos += n + 12
    raise ValueError('Invalid PNG structure')


def icon_names(info):
    names = []
    for key in ('CFBundleIcons', 'CFBundleIcons~ipad'):
        group = info.get(key, {})
        primary = group.get('CFBundlePrimaryIcon', {}) if isinstance(group, dict) else {}
        if isinstance(primary, dict):
            names.extend(primary.get('CFBundleIconFiles', []) or [])
            names.append(primary.get('CFBundleIconName'))
    names.extend(info.get('CFBundleIconFiles', []) or [])
    names.extend([info.get('CFBundleIconFile'), info.get('CFBundleIconName')])
    return {Path(n).stem.lower() for n in names if isinstance(n, str) and n}


def extract_icon(archive, app, info, temp):
    declared = icon_names(info)
    candidates = []
    for member in archive.infolist():
        path = PurePosixPath(member.filename)
        if str(path.parent) != app or path.suffix.lower() != '.png':
            continue
        if member.file_size > 32 * 1024 * 1024:
            continue
        stem = re.sub(r'(?:@[123]x|~(?:iphone|ipad))', '', path.stem.lower())
        exact = stem in declared or path.stem.lower() in declared
        # AppIcon60x60 is a compiled variant of the declared AppIcon set.
        matched = exact or any(re.fullmatch(re.escape(n) + r'\d+x\d+', stem) for n in declared)
        fallback = bool(re.fullmatch(r'(?:appicon|icon)(?:[-_]?\d+(?:x\d+)?)?', stem))
        if not matched and not fallback:
            continue
        try:
            raw = archive.read(member)
            w, h, cgbi = png_details(raw)
        except ValueError:
            continue
        candidates.append((matched, w * h, member.filename, raw, cgbi))
    for _, _, _, raw, cgbi in sorted(candidates, reverse=True):
        if not cgbi:
            return raw
        src, dst = temp / 'optimized.png', temp / 'normalized.png'
        src.write_bytes(raw)
        dst.unlink(missing_ok=True)
        try:
            subprocess.run(['xcrun', '-sdk', 'iphoneos', 'pngcrush',
                            '-revert-iphone-optimizations', str(src), str(dst)],
                           check=True, capture_output=True, timeout=60)
            normal = dst.read_bytes()
            if not png_details(normal)[2]:
                return normal
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f'Warning: unable to normalize an icon: {exc}')
    return None


def placeholder(bundle):
    """A deterministic valid PNG when an IPA has no loose primary icon."""
    seed = hashlib.sha256(bundle.encode()).digest()
    color = bytes(45 + x % 130 for x in seed[:3])
    width = 128
    rows = []
    for y in range(width):
        row = bytearray(b'\x00')
        for x in range(width):
            # Simple white app glyph on a colored background.
            glyph = 36 <= x < 92 and 36 <= y < 92 and (x < 44 or x >= 84 or y < 44 or y >= 84)
            row.extend(b'\xff\xff\xff' if glyph else color)
        rows.append(row)
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (PNG + chunk(b'IHDR', struct.pack('>IIBBBBB', width, width, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b''.join(rows))) + chunk(b'IEND', b''))


def signed_entitlements(archive, app, info, temp):
    executable = required(info, 'CFBundleExecutable')
    if executable in ('.', '..') or '/' in executable or '\\' in executable:
        raise ValueError('Invalid CFBundleExecutable')
    # Copy only the named executable to a controlled temporary path; never run it.
    binary = temp / 'inspect-macho'
    with archive.open(f'{app}/{executable}') as src, binary.open('wb') as out:
        shutil.copyfileobj(src, out, 1024 * 1024)
    result = subprocess.run(['codesign', '-d', '--entitlements', ':-', str(binary)],
                            capture_output=True, timeout=90)
    if result.returncode:
        if b'code object is not signed at all' in result.stderr:
            print(f'Warning: unsigned executable: {app}/{executable}')
            return set()
        raise RuntimeError(f'codesign failed for {app}: {result.stderr.decode(errors="replace")}')
    raw = result.stdout.strip()
    if not raw:
        return set()
    parsed = plistlib.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError('Entitlements are not a dictionary')
    return set(parsed)


def inspect_ipa(path, temp):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError('Duplicate ZIP member names')
        mains = [n for n in names if re.fullmatch(r'Payload/[^/]+\.app/Info\.plist', n)]
        if len(mains) != 1:
            raise ValueError('Expected exactly one top-level Payload/*.app/Info.plist')
        main = mains[0]
        app = main.rsplit('/', 1)[0]
        info = plistlib.loads(archive.read(main))
        bundle = required(info, 'CFBundleIdentifier')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', bundle):
            raise ValueError(f'Unsafe or invalid bundle identifier: {bundle!r}')
        name = text(info.get('CFBundleDisplayName')) or text(info.get('CFBundleName')) or bundle
        version = {'version': required(info, 'CFBundleShortVersionString'),
                   'buildVersion': required(info, 'CFBundleVersion')}
        if text(info.get('MinimumOSVersion')):
            version['minOSVersion'] = text(info['MinimumOSVersion'])
        entitlements, privacy = set(), {}
        plists = [main] + sorted(n for n in names if n.startswith(app + '/') and n != main
                                 and re.search(r'\.(?:appex|app)/Info\.plist$', n))
        for member in plists:
            subinfo = info if member == main else plistlib.loads(archive.read(member))
            for k, v in subinfo.items():
                if 'UsageDescription' in k and isinstance(v, str) and v.strip():
                    privacy.setdefault(k, v)
            entitlements.update(signed_entitlements(archive, member.rsplit('/', 1)[0], subinfo, temp))
        return {'bundleIdentifier': bundle, 'name': name, 'version': version,
                'entitlements': entitlements, 'privacy': privacy,
                'icon': extract_icon(archive, app, info, temp)}


def generate(repository, token, root=ROOT):
    owner, repo = repository.split('/')
    base = f'https://raw.githubusercontent.com/{quote(owner, safe="")}/{quote(repo, safe="")}/main'
    source = {'name': os.getenv('SOURCE_NAME') or repo,
              'identifier': os.getenv('SOURCE_IDENTIFIER') or f'com.github.{owner.lower()}.{repo.lower()}',
              'sourceURL': base + '/repo.json', 'apps': [], 'news': []}
    developer = os.getenv('DEVELOPER_NAME') or f'{owner} (publisher)'
    releases = [r for r in pages(f'/repos/{repository}/releases', token)
                if not r.get('draft') and r.get('published_at')]
    releases.sort(key=lambda r: (r['published_at'], r['id']), reverse=True)
    apps, icons, seen = {}, {}, {}
    with tempfile.TemporaryDirectory(prefix='ipa-source-') as directory:
        temp = Path(directory)
        for release in releases:
            assets = sorted(pages(f"/repos/{repository}/releases/{release['id']}/assets", token),
                            key=lambda a: (a['name'].lower(), a['id']))
            for asset in assets:
                if not asset['name'].lower().endswith('.ipa') or asset.get('state') != 'uploaded':
                    continue
                print(f"Inspecting {release['tag_name']} / {asset['name']}", flush=True)
                path = temp / 'app.ipa'
                try:
                    digest = download(repository, asset, token, path)
                    data = inspect_ipa(path, temp)
                finally:
                    path.unlink(missing_ok=True)
                bundle = data['bundleIdentifier']
                notes = text(release.get('body'))
                v = dict(data['version'], date=release['published_at'],
                         downloadURL=asset['browser_download_url'], size=asset['size'], sha256=digest)
                if notes:
                    v['localizedDescription'] = notes
                if bundle not in apps:
                    apps[bundle] = {'name': data['name'], 'bundleIdentifier': bundle,
                                    'developerName': developer,
                                    'localizedDescription': notes or f"{data['name']} — published via GitHub Releases.",
                                    'iconURL': f'{base}/icons/{quote(bundle, safe="")}.png',
                                    'versions': [], 'appPermissions': {'entitlements': [], 'privacy': {}},
                                    'version': v['version'], 'versionDate': v['date'],
                                    'downloadURL': v['downloadURL'], 'size': v['size'],
                                    'versionDescription': notes, 'beta': bool(release.get('prerelease'))}
                    seen[bundle] = set()
                app = apps[bundle]
                key = (v['version'], v['buildVersion'])
                if key in seen[bundle]:
                    print(f'Warning: duplicate {bundle} version/build {key}; keeping first published-order asset.')
                    continue
                seen[bundle].add(key)
                app['versions'].append(v)
                perms = app['appPermissions']
                perms['entitlements'] = sorted(set(perms['entitlements']) | data['entitlements'])
                for k, val in data['privacy'].items():
                    perms['privacy'].setdefault(k, val)
                if data['icon'] and bundle not in icons:
                    icons[bundle] = data['icon']
    # Nothing is changed until all IPA inspections finish successfully.
    icon_dir = root / 'icons'
    icon_dir.mkdir(parents=True, exist_ok=True)
    for bundle in apps:
        if bundle not in icons:
            print(f'Warning: no loose primary icon found for {bundle}; checking override or using placeholder.')
            override = root / 'icon-overrides' / (bundle + '.png')
            if override.is_file():
                raw = override.read_bytes()
                if png_details(raw)[2]:
                    raise ValueError(f'Override must be a standard PNG: {override}')
                icons[bundle] = raw
            else:
                icons[bundle] = placeholder(bundle)
    for bundle, raw in icons.items():
        (icon_dir / f'{bundle}.png').write_bytes(raw)
    expected = {f'{bundle}.png' for bundle in apps}
    for old in icon_dir.glob('*.png'):
        if old.name not in expected:
            old.unlink()
    source['apps'] = sorted(apps.values(), key=lambda a: (a['name'].casefold(), a['bundleIdentifier']))
    (root / 'repo.json').write_text(json.dumps(source, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f"Generated {len(apps)} apps / {sum(len(a['versions']) for a in apps.values())} versions.")
    print(source['sourceURL'])
    return source


if __name__ == '__main__':
    generate(os.environ['GITHUB_REPOSITORY'], os.environ['GITHUB_TOKEN'])
