"""Check installed artifacts without starting the GUI or an emulator."""
from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path
import subprocess
import sys


def validate(root: Path, mingw: Path | None = None) -> None:
    windows = os.name == 'nt'
    suffix = '.exe' if windows else ''
    python = root / ('.venv/Scripts/python.exe' if windows else '.venv/bin/python')
    binaries = [root / f'workspace/qemu-7.1/build/{name}{suffix}' for name in ('qemu-system-x86_64', 'qemu-img')]
    binaries.append(root / ('hdc/bin/windows/hdc.exe' if windows else 'hdc/bin/linux/hdc'))
    required = [python, *binaries, root / 'assets/browser/KurumiBrowser.hap']
    if windows:
        required.append(root / '.venv/Scripts/pythonw.exe')
        sys.path.insert(0, str(root))
        from hdc.build import WINDOWS_RUNTIME_LIBRARIES
        required.extend(root / 'hdc/bin/windows' / name for name in WINDOWS_RUNTIME_LIBRARIES)
    for path in required:
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f'Missing or empty installation artifact: {path}')
    environment = os.environ.copy()
    if mingw is not None:
        environment['PATH'] = str(mingw) + os.pathsep + environment.get('PATH', '')
    ffmpeg = shutil.which('ffmpeg.exe' if windows else 'ffmpeg', path=environment.get('PATH', ''))
    if ffmpeg is None:
        raise RuntimeError('FFmpeg was not found in the installation environment')
    for binary in binaries:
        subprocess.run([str(binary), '-v' if binary == binaries[-1] else '--version'], env=environment, check=True, timeout=30)
    subprocess.run([str(python), '-c', 'import imgui_bundle, PIL, psutil, mitmproxy'], cwd=root, env=environment, check=True, timeout=60)
    subprocess.run([str(Path(ffmpeg).resolve()), '-version'], env=environment, check=True, timeout=30, stdout=subprocess.DEVNULL)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--mingw-bin', type=Path)
    args = parser.parse_args()
    try:
        validate(args.root, args.mingw_bin)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'[X] Installation validation failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
