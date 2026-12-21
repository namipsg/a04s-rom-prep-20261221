#!/usr/bin/env python3
"""Prepare and inspect a super image using published tools; never access USB."""

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import traceback
import zipfile


def run(args, cwd=None, capture=False):
    print('+', ' '.join(map(str, args)), flush=True)
    return subprocess.run(list(map(str, args)), cwd=cwd, check=True,
                          text=True, capture_output=capture)


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def verify_digest(path, expected):
    if not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('Expected SHA-256 must contain exactly 64 lowercase hex characters')
    actual = digest(path)
    if actual != expected:
        raise ValueError(f'Checksum mismatch for {Path(path).name}: {actual}')
    return actual


def download(url, target, expected):
    if not url.startswith('https://'):
        raise ValueError('Downloads must use HTTPS')
    run(['curl', '--fail', '--location', '--retry', '3', '--connect-timeout', '30',
         '--max-time', '1800', '--proto', '=https', '--proto-redir', '=https',
         '--output', target, url])
    return verify_digest(target, expected)


def validate_layout(metadata, manifest, replacement_size=None):
    devices = metadata.get('block_devices', [])
    if len(devices) != 1 or devices[0].get('name') != 'super':
        raise ValueError('Expected exactly one physical super block device')
    if int(devices[0]['size']) != manifest['super_bytes']:
        raise ValueError('Super size does not match the connected phone')
    groups = {item['name']: item for item in metadata.get('groups', [])}
    group = groups.get(manifest['group'])
    if group is None or int(group['maximum_size']) != manifest['group_maximum_bytes']:
        raise ValueError('Logical partition group does not match the phone')
    parts = {item['name']: item for item in metadata.get('partitions', [])}
    expected = manifest['stock_partition_bytes'].copy()
    if replacement_size is not None:
        expected['system'] = replacement_size
    if set(parts) != set(expected):
        raise ValueError(f'Unexpected logical partitions: {sorted(parts)}')
    total = 0
    for name, size in expected.items():
        part = parts[name]
        if int(part['size']) != size or part.get('group_name') != manifest['group']:
            raise ValueError(f'Partition {name} has an unexpected size or group')
        total += size
    if total > manifest['group_maximum_bytes']:
        raise ValueError('Logical partitions exceed the group capacity')
    return {'partition_bytes': expected, 'total_bytes': total,
            'free_group_bytes': manifest['group_maximum_bytes'] - total}


def parse_properties(text):
    return dict(line.split('=', 1) for line in text.splitlines()
                if '=' in line and not line.startswith('#'))


def inspect_system(path, manifest):
    description = run(['file', '-b', path], capture=True).stdout.strip()
    if 'ext' not in description.lower() or 'filesystem' not in description.lower():
        raise ValueError(f'This preparation expects an ext-family GSI, got: {description}')
    properties = {}
    for location in ['/system/build.prop', '/build.prop']:
        result = run(['debugfs', '-R', f'cat {location}', path], capture=True)
        properties.update(parse_properties(result.stdout))
    if properties.get('ro.build.version.sdk') != str(manifest['android_sdk']):
        raise ValueError('GSI Android SDK does not match the selected Android 14 target')
    abi_values = [value for key, value in properties.items() if 'cpu.abi' in key]
    if not any('arm64-v8a' in value for value in abi_values):
        raise ValueError('ARM64 ABI was not established from the GSI build properties')
    listings = []
    for directory in ['/system/priv-app', '/priv-app', '/system/product/priv-app',
                      '/product/priv-app', '/system/app', '/app']:
        listings.append(run(['debugfs', '-R', f'ls -p {directory}', path], capture=True).stdout)
    names = '\n'.join(listings)
    if manifest['google_apps'] and not ('GmsCore' in names and 'Phonesky' in names):
        raise ValueError('Both Google Play services and Play Store directories were not established')
    return {'filesystem_description': description,
            'properties': {key: value for key, value in properties.items()
                           if key.startswith(('ro.build.version.', 'ro.lineage.')) or 'cpu.abi' in key},
            'google_play_services_directory_found': 'GmsCore' in names,
            'play_store_directory_found': 'Phonesky' in names}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--upstream', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != 'linux' or os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('The complete build runs only on a disposable Linux GitHub Actions runner')
    upstream = args.upstream.resolve()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    report_dir = work / 'report'
    report_dir.mkdir(exist_ok=True)
    temp = work / 'intermediates'
    temp.mkdir(exist_ok=True)
    output = work / 'output'
    output.mkdir(exist_ok=True)
    stock = work / 'stock'
    stock.mkdir(exist_ok=True)
    manifest = json.loads(Path('manifest.json').read_text())
    report = {'manifest': manifest, 'success': False, 'phone_operations_performed': False}
    stock_verified = False
    try:
        report['initial_free_bytes'] = shutil.disk_usage(work).free
        # With intermediates retired below, the largest valid image needs under
        # 29 GiB at peak, including the complete stock recovery archives.
        if report['initial_free_bytes'] < 32 * 1024 ** 3:
            raise ValueError('At least 32 GiB free is required for validated image preparation')
        revision = run(['git', 'rev-parse', 'HEAD'], cwd=upstream, capture=True).stdout.strip()
        if revision != manifest['upstream_commit']:
            raise ValueError('Upstream checkout differs from the pinned commit')
        loader_zip = temp / 'samloader.zip'
        download(manifest['samloader_url'], loader_zip, manifest['samloader_sha256'])
        with zipfile.ZipFile(loader_zip) as archive:
            members = [name for name in archive.namelist() if Path(name).name == 'samloader']
            if len(members) != 1:
                raise ValueError('Release archive must contain exactly one samloader binary')
            loader = temp / 'samloader'
            loader.write_bytes(archive.read(members[0]))
            loader.chmod(0o755)
        run([loader, '--version'])
        run([loader, 'download', '--model', manifest['model'], '--region', manifest['region'],
             '--version', manifest['firmware_version'], '--select', 'bl,ap,cp,csc,home_csc',
             '--threads', '6', '--out-dir', stock])
        archives = sorted(stock.rglob('*.tar.md5'))
        if not archives or not any(p.name.startswith('AP_') for p in archives):
            raise ValueError('The matching Samsung firmware components were not downloaded')
        run([loader, 'verify-md5', *archives])
        report['stock_components_sha256'] = {p.name: digest(p) for p in archives}
        stock_verified = True
        aps = [p for p in archives if p.name.startswith('AP_')]
        if len(aps) != 1 or manifest['firmware_version'].split('/')[0] not in aps[0].name:
            raise ValueError('Expected exactly one matching AP archive')
        base = temp / 'base'
        base.mkdir()
        packed = base / 'super.img.lz4'
        with tarfile.open(aps[0], 'r:') as archive:
            members = [m for m in archive.getmembers() if Path(m.name).name == 'super.img.lz4']
            if len(members) != 1 or not members[0].isfile():
                raise ValueError('AP archive must contain exactly one regular super.img.lz4')
            with archive.extractfile(members[0]) as src, packed.open('wb') as dest:
                shutil.copyfileobj(src, dest, length=8 * 1024 * 1024)
        unpacked = base / 'decompressed-super.img'
        run(['lz4', '-d', packed, unpacked])
        packed.unlink()
        raw = base / 'super.img'
        if 'sparse image' in run(['file', '-b', unpacked], capture=True).stdout.lower():
            run(['simg2img', unpacked, raw])
            unpacked.unlink()
        else:
            unpacked.rename(raw)
        tools = upstream / 'tools' / 'lpunpack_and_lpmake'
        for name in ['lpdump', 'lpunpack', 'lpmake']:
            (tools / name).chmod(0o755)
        before = json.loads(run([tools / 'lpdump', raw, '-j'], capture=True).stdout)
        report['stock_layout_validation'] = validate_layout(before, manifest)
        (report_dir / 'stock-layout.json').write_text(json.dumps(before, indent=2) + '\n')
        parts = base / 'super'
        parts.mkdir()
        run([tools / 'lpunpack', raw, parts])
        preserved = {name: digest(parts / f'{name}.img') for name in manifest['stock_partition_bytes']
                     if name != 'system'}
        package = temp / manifest['gsi_filename']
        download(manifest['gsi_url'], package, manifest['gsi_sha256'])
        image = temp / 'custom_system.img'
        with gzip.open(package, 'rb') as src, image.open('wb') as dest:
            shutil.copyfileobj(src, dest, length=8 * 1024 * 1024)
        package.unlink()
        if 'sparse image' in run(['file', '-b', image], capture=True).stdout.lower():
            converted = temp / 'custom_system.raw'
            run(['simg2img', image, converted])
            image.unlink()
            converted.rename(image)
        report['system_inspection'] = inspect_system(image, manifest)
        report['gsi_raw_sha256'] = digest(image)
        replacement_size = image.stat().st_size
        if replacement_size % 4096:
            raise ValueError('GSI image size is not aligned to the partition block size')
        prospective = json.loads(json.dumps(before))
        for part in prospective['partitions']:
            if part['name'] == 'system':
                part['size'] = replacement_size
        validate_layout(prospective, manifest, replacement_size)
        repacked = temp / 'repacked-super.img'
        run(['sudo', 'env', 'NO_COLOR=1', 'TERM=dumb', 'sh', '-e', './scripts/repacksuper.sh',
             '-s', '-r', temp, base, image, repacked], cwd=upstream)
        # Metadata and original partition digests are now retained in the report.
        # Release the base and duplicate GSI before expanding the output image.
        shutil.rmtree(base)
        image.unlink()
        repacked_raw = temp / 'repacked-super.raw'
        run(['simg2img', repacked, repacked_raw])
        if repacked_raw.stat().st_size != manifest['super_bytes']:
            raise ValueError('Expanded output exceeds or differs from the phone super partition')
        after = json.loads(run([tools / 'lpdump', repacked_raw, '-j'], capture=True).stdout)
        report['output_layout_validation'] = validate_layout(after, manifest, replacement_size)
        (report_dir / 'output-layout.json').write_text(json.dumps(after, indent=2) + '\n')
        check_dir = temp / 'output-partitions'
        check_dir.mkdir()
        run([tools / 'lpunpack', repacked_raw, check_dir])
        actual = {name: digest(check_dir / f'{name}.img') for name in preserved}
        if actual != preserved:
            raise ValueError('A retained Samsung partition changed content')
        if digest(check_dir / 'system.img') != report['gsi_raw_sha256']:
            raise ValueError('Output system does not match the inspected GSI')
        report['preserved_partition_sha256'] = actual
        shutil.rmtree(check_dir)
        repacked_raw.unlink()
        tar_path = output / 'AP_A047F_LineageOS21_GApps_super.tar'
        with tarfile.open(tar_path, 'w') as archive:
            archive.add(repacked, arcname='super.img', recursive=False)
        report['output_tar_bytes'] = tar_path.stat().st_size
        report['output_tar_sha256'] = digest(tar_path)
        (output / 'SHA256SUMS').write_text(f"{report['output_tar_sha256']}  {tar_path.name}\n")
        report['success'] = True
        report['remaining_validation'] = ['Phone boot', 'Hardware functions', 'Google Play login/certification',
                                          'Measured performance', 'USB flashing connection']
    except Exception as error:
        report['error'] = str(error)
        traceback.print_exc()
        raise
    finally:
        (report_dir / 'preparation-report.json').write_text(json.dumps(report, indent=2) + '\n')
        shutil.rmtree(temp, ignore_errors=True)
        if not stock_verified:
            shutil.rmtree(stock, ignore_errors=True)
        if not report['success']:
            shutil.rmtree(output, ignore_errors=True)
        print('Large task-owned intermediate images cleaned.', flush=True)


if __name__ == '__main__':
    main()
