from __future__ import annotations

import os
import shutil
import subprocess
import sys

from configure_qemu_build import BUILD_PATH, main as configure_qemu_build


QEMU_TARGET = "qemu-system-x86_64"
QEMU_BINARY = BUILD_PATH / QEMU_TARGET


def fail(message: str) -> int:

    print(f"[X] QEMU build failed: {message}", file=sys.stderr)

    return 1


def main() -> int:

    # Este primeiro fluxo valida o toolchain nativo usado pelo host Linux.
    if not sys.platform.startswith("linux"):
        return fail("this build command currently supports Linux only")

    if configure_qemu_build() != 0:
        return 1

    ninja = shutil.which("ninja")
    if ninja is None:
        return fail("ninja was not found in PATH")

    try:
        subprocess.run(
            [ninja, QEMU_TARGET],
            cwd=BUILD_PATH,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        return fail(str(error))

    if not QEMU_BINARY.is_file():
        return fail(f"build completed without creating {QEMU_BINARY}")

    if not os.access(QEMU_BINARY, os.X_OK):
        return fail(f"QEMU binary is not executable: {QEMU_BINARY}")

    print(f"[OK] QEMU binary built at {QEMU_BINARY}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
