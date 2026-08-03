from __future__ import annotations

import os
import shutil
import subprocess
import sys

from prepare_qemu_worktree import WORKTREE_PATH


BUILD_PATH = WORKTREE_PATH / "build"
CONFIGURE_PATH = WORKTREE_PATH / "configure"

CONFIGURE_ARGUMENTS = (

    "--target-list=x86_64-softmmu",
    "--enable-sdl",
    "--enable-opengl",
    "--enable-slirp",
    "--disable-gtk",
    "--disable-docs",
    "--disable-tools",
    "--disable-werror",

)


def fail(message: str) -> int:

    print(f"[X] QEMU build configuration failed: {message}", file=sys.stderr)
    
    return 1


def configure_command() -> list[str]:

    # No Windows o configure precisa ser interpretado pelo Bash do MSYS2.
    if os.name == "nt":
        bash = shutil.which("bash")
        if bash is None:
            raise FileNotFoundError("bash was not found in PATH")

        return [bash, "../configure", *CONFIGURE_ARGUMENTS]

    return ["../configure", *CONFIGURE_ARGUMENTS]


def main() -> int:

    if not CONFIGURE_PATH.is_file():
        return fail(
            "prepared QEMU worktree was not found; "
            "run scripts/setup_qemu_worktree.py first"
        )

    build_file = BUILD_PATH / "build.ninja"
    if build_file.is_file():
        print(f"[OK] QEMU build is already configured at {BUILD_PATH}")
        return 0

    BUILD_PATH.mkdir(parents=True, exist_ok=True)

    try:
        command = configure_command()
        subprocess.run(command, cwd=BUILD_PATH, check=True)
    except (FileNotFoundError, OSError, subprocess.CalledProcessError) as error:
        return fail(str(error))

    if not build_file.is_file():
        return fail("configure completed without creating build.ninja")

    print(f"[OK] QEMU build configured at {BUILD_PATH}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
