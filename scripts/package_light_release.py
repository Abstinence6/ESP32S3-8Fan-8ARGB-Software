"""Prepare exact Light GitHub Release assets locally. Does not publish or flash."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

from pc_app.light import firmware_update as firmware, release_updates as releases, verify_bundle


def valid_commit(commit):
    if not releases.COMMIT.fullmatch(commit):
        raise ValueError('Expected an exact lowercase source commit SHA-1.')
    return commit


def windows_identity(version, commit):
    if releases.WINDOWS.version(version) is None:
        raise ValueError('Expected a stable Light Windows version MAJOR.MINOR.PATCH.')
    return dict(product='FanARGBLight', version=version, commit=valid_commit(commit))


def windows_tag(tag):
    prefix = releases.WINDOWS.prefix
    version = tag.removeprefix(prefix)
    if version == tag or releases.WINDOWS.version(version) is None:
        raise ValueError('Expected a stable light-windows-vMAJOR.MINOR.PATCH tag.')
    return version


def windows_resource(version, commit):
    if (version, commit) == ('development', 'unknown'):
        parts = (0, 0, 0, 0)
    else:
        windows_identity(version, commit)
        parts = (*map(int, version.split('.')), 0)
    return f'''VSVersionInfo(
  ffi=FixedFileInfo(filevers={parts}, prodvers={parts}, mask=0x3f,
                    flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('FileDescription', 'FanARGB Light'),
    StringStruct('ProductName', 'FanARGBLight'),
    StringStruct('OriginalFilename', 'FanARGBLight.exe'),
    StringStruct('FileVersion', '{version}'),
    StringStruct('ProductVersion', '{version}'),
    StringStruct('SourceCommit', '{commit}'),
  ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])
'''


def windows_package(executable, data):
    return releases.WINDOWS, verify_bundle.inspect_executable(executable, data)


def firmware_package(data, commit, signature_der, public_pem):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    digest = sha256(data).hexdigest()
    image = firmware.inspect_image(data, digest)
    channel = releases.FIRMWARE[image.variant]
    key = serialization.load_pem_public_key(public_pem)
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError('Firmware publisher must use ECDSA P-256.')
    r, s = utils.decode_dss_signature(signature_der)
    publisher = key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint).hex()
    record = releases.Release(str(image.release), valid_commit(commit), len(data), digest, image.elf,
                              image.pin_map.hex(), f'{r:064x}{s:064x}')
    releases.verify(channel, record, data, publisher)
    return channel, record


def firmware_unsigned_package(data, commit):
    digest = sha256(data).hexdigest()
    image = firmware.inspect_image(data, digest)
    channel = releases.FIRMWARE[image.variant]
    record = releases.Release(str(image.release), valid_commit(commit), len(data), digest,
                              image.elf, image.pin_map.hex(), '')
    releases.verify(channel, record, data)
    return channel, record


def dump(fields):
    return (json.dumps(fields, sort_keys=True, indent=2) + '\n').encode('utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='mode', required=True)
    identity = sub.add_parser('identity')
    identity.add_argument('version')
    identity.add_argument('commit')
    identity.add_argument('output', type=Path)
    identity.add_argument('--resource', type=Path)
    tag = sub.add_parser('windows-tag')
    tag.add_argument('tag')
    windows = sub.add_parser('windows')
    windows.add_argument('asset', type=Path)
    windows.add_argument('output', type=Path)
    c6 = sub.add_parser('firmware')
    c6.add_argument('asset', type=Path)
    c6.add_argument('commit')
    c6.add_argument('signature', type=Path, help='detached SHA-256 ECDSA DER signature')
    c6.add_argument('publisher', type=Path, help='PEM public key already trusted on the controller')
    c6.add_argument('output', type=Path)
    unsigned = sub.add_parser('firmware-unsigned')
    unsigned.add_argument('asset', type=Path)
    unsigned.add_argument('commit')
    unsigned.add_argument('output', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.mode == 'windows-tag':
            print(windows_tag(args.tag))
            return
        if args.mode == 'identity':
            record = (dict(product='FanARGBLight', version=args.version, commit=args.commit)
                      if (args.version, args.commit) == ('development', 'unknown')
                      else windows_identity(args.version, args.commit))
            args.output.write_bytes(dump(record))
            if args.resource is not None:
                args.resource.write_text(windows_resource(args.version, args.commit), encoding='ascii')
            return
        data = releases.read_asset(args.asset, releases.WINDOWS.limit if args.mode == 'windows' else firmware.MAX_IMAGE)
        if args.mode == 'windows':
            channel, record = windows_package(args.asset, data)
        elif args.mode == 'firmware-unsigned':
            channel, record = firmware_unsigned_package(data, args.commit)
        else:
            channel, record = firmware_package(data, args.commit, releases.read_asset(args.signature, 256),
                                               releases.read_asset(args.publisher, 4096))
        manifest = dump(record.metadata(channel))
        releases._record(channel, channel.prefix + record.version, record.version, manifest, len(data))
        args.output.mkdir(parents=True, exist_ok=True)
        binary, metadata = args.output / channel.asset, args.output / channel.manifest
        if binary.resolve() != args.asset.resolve():
            with binary.open('xb') as output:
                output.write(data)
        with metadata.open('xb') as output:
            output.write(manifest)
        print(f'{channel.repo} · {channel.prefix}{record.version} · {record.commit}\n'
              f'{binary}\n{metadata}\nSHA-256 {record.digest}')
    except (OSError, ValueError, TypeError, KeyError, ImportError) as exc:
        parser.exit(2, f'{exc}\n')


if __name__ == '__main__':
    main()
