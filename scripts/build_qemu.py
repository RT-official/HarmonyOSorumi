from __future__ import annotations

import os
import shutil
import subprocess
import sys

from configure_qemu_build import BUILD_PATH, main as configure_qemu_build


def fail(message: str) -> int:

    print(f"[X] QEMU build failed: {message}", file=sys.stderr)

    return 1


def qemu_target() -> str:

    # O Ninja mantém a extensão nativa do executável gerado pelo host.
    if os.name == "nt":
        return "qemu-system-x86_64.exe"

    if sys.platform.startswith("linux"):
        return "qemu-system-x86_64"

    raise RuntimeError(f"unsupported build host: {sys.platform}")


def main() -> int:

    try:
        target = qemu_target()
    except RuntimeError as error:
        return fail(str(error))

    if configure_qemu_build() != 0:
        return 1

    ninja = shutil.which("ninja")
    if ninja is None:
        return fail("ninja was not found in PATH")

    try:
        subprocess.run(
            [ninja, target],
            cwd=BUILD_PATH,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        return fail(str(error))

    binary = BUILD_PATH / target

    if not binary.is_file():
        return fail(f"build completed without creating {binary}")

    if os.name != "nt" and not os.access(binary, os.X_OK):
        return fail(f"QEMU binary is not executable: {binary}")

    print(f"[OK] QEMU binary built at {binary}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
