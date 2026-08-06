#!/usr/bin/env python3

from pathlib import PurePath
import errno
import json
import os
import shutil
import subprocess
import sys

# Este arquivo parte de scripts/symlink-install-tree.py do QEMU oficial no
# commit 621da7789083b80d6f1ff1c0fb499334007b4f51. O SHA-256 upstream é
# a02aa1a3555231437dc54edfe55fc5958a2d8497a3fe7d9d3e5b96eb42ee338a.

def destdir_join(d1: str, d2: str) -> str:
    if not d1:
        return d2
    # c:\destdir + c:\prefix must produce c:\destdir\prefix
    return str(PurePath(d1, *PurePath(d2).parts[1:]))

introspect = os.environ.get('MESONINTROSPECT')
out = subprocess.run([*introspect.split(' '), '--installed'], stdout=subprocess.PIPE, check=True).stdout

for source, dest in json.loads(out).items():

    assert os.path.isabs(source)
    
    bundle_dest = destdir_join('qemu-bundle', dest)
    path = os.path.dirname(bundle_dest)
    
    try:
        os.makedirs(path, exist_ok=True)
    except BaseException as e:
        print(f'[X] error making directory {path}', file=sys.stderr)
        raise e
    
    try:
        os.symlink(source, bundle_dest)
    except BaseException as e:
    
        if isinstance(e, OSError) and e.errno == errno.EEXIST:
            continue
            
        if isinstance(e, OSError) and getattr(e, 'winerror', None) == 1314:
            # Sem Developer Mode, o Windows pode negar symlinks. O bundle ainda
            # precisa manter BIOS, keymaps e demais dados no layout esperado.
            if os.path.isfile(source):
                shutil.copy2(source, bundle_dest)
            elif os.path.isdir(source):
                shutil.copytree(source, bundle_dest, dirs_exist_ok=True)
            continue
        else:
            print(f'[X] error making symbolic link {dest}', file=sys.stderr)
            raise e
