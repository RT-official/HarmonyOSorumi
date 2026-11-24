from __future__ import annotations

import gzip
import io
import json
from pathlib import Path

from harmony.ext4 import Ext4Image


BOOTSTRAP = b"""#!/bin/sh
echo '[generic-qemu] bootstrap starting'
mount -t devtmpfs devtmpfs /dev 2>/dev/null || true
mount -t proc proc /proc
mkdir -p /newroot
mount -t ext4 -o ro /dev/vda /newroot || exec /bin/sh
mkdir -p /newroot/vendor /newroot/sys_prod /newroot/data
mount -t ext4 -o ro /dev/vdb /newroot/vendor || exec /bin/sh
mount -t ext4 -o ro /dev/vdc /newroot/sys_prod || exec /bin/sh
echo '[generic-qemu] checking and expanding userdata filesystem'
mount --bind /dev /newroot/dev || exec /bin/sh
/bin/chroot /newroot /bin/e2fsck -pf /dev/vdd || true
/bin/chroot /newroot /bin/resize2fs /dev/vdd || true
umount /newroot/dev
mount -t ext4 /dev/vdd /newroot/data || exec /bin/sh
if [ -b /dev/vdf ]; then
    mount -t tmpfs -o mode=0755 tmpfs /newroot/module_update || exec /bin/sh
    mkdir -p /newroot/module_update/ArkWebCore
    mount -t ext4 -o ro /dev/vdf /newroot/module_update/ArkWebCore || exec /bin/sh
    echo '[generic-qemu] ArkWebCore module mounted from /dev/vdf'
fi
mkdir -p /newroot/data/storage/el1 /newroot/data/storage/el2
chmod 0711 /newroot/data/storage /newroot/data/storage/el1 /newroot/data/storage/el2
chown 1000:1000 /newroot/data/storage /newroot/data/storage/el1 /newroot/data/storage/el2
mount --bind /generic-init.cfg /newroot/system/etc/init.cfg || exec /bin/sh
mount --bind /generic-ohos.para /newroot/system/etc/param/ohos.para || exec /bin/sh
mount --bind /generic-console.cfg /newroot/system/etc/init/console.cfg || exec /bin/sh
mount --bind /generic-hdc.para /newroot/system/etc/param/hdc.para || exec /bin/sh
mount --bind /generic-hdcd.cfg /newroot/system/etc/init/hdcd.cfg || exec /bin/sh
mount --bind /generic-libabilityms.z.so /newroot/system/lib64/platformsdk/libabilityms.z.so || exec /bin/sh
mount --bind /generic-ethernet_interfaces.json /newroot/system/etc/communication/netmanager_ext/ethernet_interfaces.json || exec /bin/sh
/bin/ifconfig eth0 10.0.2.15 netmask 255.255.255.0 up || true
/bin/route add default gw 10.0.2.2 dev eth0 2>/dev/null || true
echo '[generic-qemu] slirp network: eth0 10.0.2.15/24 gw 10.0.2.2 dns 10.0.2.3'
if [ -x /newroot/system/bin/sa_main ]; then
    echo '[generic-qemu] system executable check: ok'
else
    echo '[generic-qemu] system executable check: FAILED'
fi
if [ -x /newroot/vendor/bin/hdf_devhost ]; then
    echo '[generic-qemu] vendor executable check: ok'
else
    echo '[generic-qemu] vendor executable check: FAILED'
fi
mkdir -p /newroot/dev /newroot/proc /newroot/sys
mount --move /proc /newroot/proc
mount -t sysfs sysfs /newroot/sys
mount --move /dev /newroot/dev
echo '[generic-qemu] entering system root'
exec /bin/chroot /newroot /bin/init
"""

MAX_RAMDISK_BYTES = 64 * 1024 * 1024
# API 18 KeepAbilityAlive crash threshold, preserved from the research runtime.
ABILITY_OFFSET = 0x1C7F3B
ABILITY_EXPECTED = bytes.fromhex('83 f8 03')
ABILITY_PATCHED = bytes.fromhex('83 f8 7f')


def read_records(source: Path) -> list[tuple[list[int], str, bytes]]:
    with gzip.open(source, 'rb') as stream:
        data = stream.read(MAX_RAMDISK_BYTES + 1)
    if len(data) > MAX_RAMDISK_BYTES:
        raise ValueError('Ramdisk exceeds the preparation size limit')
    offset, records, names = 0, [], set()
    while offset + 110 <= len(data):
        header = data[offset:offset + 110]
        if header[:6] != b'070701':
            raise ValueError('Expected a newc ramdisk archive')
        fields = [int(header[pos:pos + 8], 16) for pos in range(6, 110, 8)]
        size, name_size = fields[6], fields[11]
        offset += 110
        if not 1 <= name_size <= 4096 or offset + name_size > len(data):
            raise ValueError('Invalid ramdisk entry name')
        name_bytes = data[offset:offset + name_size]
        if name_bytes[-1:] != b'\0' or b'\0' in name_bytes[:-1]:
            raise ValueError('Invalid ramdisk entry name')
        name = name_bytes[:-1].decode('utf-8', 'surrogateescape')
        offset = (offset + name_size + 3) & ~3
        if offset + size > len(data):
            raise ValueError('Truncated ramdisk entry')
        payload = data[offset:offset + size]
        offset = (offset + size + 3) & ~3
        if name == 'TRAILER!!!':
            return records
        if name in names:
            raise ValueError('Duplicate ramdisk entry')
        names.add(name)
        records.append((fields, name, payload))
    raise ValueError('Ramdisk archive has no trailer')


def pack_records(records: list[tuple[list[int], str, bytes]]) -> bytes:
    output = bytearray()
    for original, name, payload in [*records, ([0] * 13, 'TRAILER!!!', b'')]:
        fields = original.copy()
        name_bytes = name.encode('utf-8', 'surrogateescape') + b'\0'
        fields[6], fields[11], fields[12] = len(payload), len(name_bytes), 0
        output.extend(b'070701' + b''.join(f'{value:08X}'.encode() for value in fields))
        output.extend(name_bytes)
        output.extend(b'\0' * (-len(output) % 4))
        output.extend(payload)
        output.extend(b'\0' * (-len(output) % 4))
    return bytes(output)


def prepare_runtime_ramdisk(source: Path, system: Path, destination: Path, checkpoint=lambda: None) -> Path:
    """Build the API 18 x86-64 research runtime from the verified source package."""
    records = read_records(source)
    if not any(name == 'init' for _, name, _ in records):
        raise ValueError('The source ramdisk has no init entry')
    with Ext4Image(system) as filesystem:
        def read(path):
            checkpoint()
            return filesystem.read_inode(filesystem.find('/system/' + path))

        def config(path):
            return json.loads(read(path).decode('utf-8'))

        init = config('etc/init.cfg')
        for job in init.get('jobs', []):
            commands = job.setdefault('cmds', [])
            commands[:] = ['sleep 0' if command in {'mksandbox system', 'mksandbox chipset'} else command for command in commands]
            if 'export TMPDIR /data/local/tmp' in commands and 'start console' not in commands:
                commands.insert(commands.index('export TMPDIR /data/local/tmp') + 1, 'start console')
            if job.get('name') == 'boot' and 'start hdcd' not in commands:
                commands.insert(0, 'start hdcd')
        console = config('etc/init/console.cfg')
        hdcd = config('etc/init/hdcd.cfg')
        for service in console.get('services', []):
            service.pop('secon', None)
        for service in hdcd.get('services', []):
            service.pop('secon', None)
            service.update(disabled=0, path=['/system/bin/hdcd', '-t', '-l5'])
        ability = bytearray(read('lib64/platformsdk/libabilityms.z.so'))
        if ability[:4] != b'\x7fELF' or ability[4:6] != b'\x02\x01' or ability[18:20] != b'\x3e\x00':
            raise ValueError('Expected an x86-64 ability library')
        if ability[ABILITY_OFFSET:ABILITY_OFFSET + 3] not in (ABILITY_EXPECTED, ABILITY_PATCHED):
            raise ValueError('Unsupported ability library for the API 18 runtime patch')
        ability[ABILITY_OFFSET:ABILITY_OFFSET + 3] = ABILITY_PATCHED
        def encode(value):
            return (json.dumps(value, indent=4) + '\n').encode()

        ethernet = {'config_ethernet_interfaces': [{'iface': 'eth0', 'caps': [], 'ip': '10.0.2.15',
                    'gateway': '10.0.2.2', 'dns': '10.0.2.3', 'netmask': '255.255.255.0',
                    'route': '0.0.0.0', 'routemask': '0.0.0.0'}]}
        additions = {
            'lib64/libcrypto_openssl.z.so': read('lib64/chipset-pub-sdk/libcrypto_openssl.z.so'),
            'generic-init.cfg': encode(init),
            'generic-ohos.para': read('etc/param/ohos.para').replace(b'const.sandbox=enable', b'const.sandbox=disable'),
            'generic-console.cfg': encode(console),
            'generic-hdc.para': read('etc/param/hdc.para').replace(b'persist.hdc.mode.tcp = "disable"', b'persist.hdc.mode.tcp = "enable"')
                + b'\npersist.hdc.port = "5555"\npersist.hdc.auth_bypass = "true"\npersist.hdc.control.shell = "true"\npersist.hdc.control.file = "true"\npersist.hdc.control.fport = "true"\n',
            'generic-hdcd.cfg': encode(hdcd),
            'generic-libabilityms.z.so': bytes(ability),
            'generic-ethernet_interfaces.json': (json.dumps(ethernet, indent=2) + '\n').encode(),
        }
    prepared = []
    for fields, name, payload in records:
        if name in additions:
            continue
        if name == 'init':
            fields = fields.copy()
            fields[1], fields[7] = 0o100755, 0
            payload = BOOTSTRAP
        prepared.append((fields, name, payload))
    for index, (name, payload) in enumerate(additions.items()):
        fields = [0] * 13
        fields[0], fields[1], fields[4] = 0x7FFFFFF0 + index, 0o100644, 1
        prepared.append((fields, name, payload))
    checkpoint()
    output = io.BytesIO()
    with gzip.GzipFile(filename='ramdisk-generic.img', mode='wb', fileobj=output, mtime=0) as stream:
        stream.write(pack_records(prepared))
    checkpoint()
    temporary = destination.with_suffix('.tmp')
    try:
        temporary.write_bytes(output.getvalue())
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination
