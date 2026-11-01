from __future__ import annotations

import filecmp
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from prepare_qemu_worktree import WORKTREE_PATH
from validate_qemu_base import MANIFEST_PATH
from validate_qemu_overlay import OVERLAY_PATH
from validate_windows_build_dependencies import (
    main as validate_windows_build_dependencies,
)


BUILD_PATH = WORKTREE_PATH / "build"
CONFIGURE_PATH = WORKTREE_PATH / "configure"

CONFIGURE_ARGUMENTS = (

    "--target-list=x86_64-softmmu",
    "--enable-sdl",
    "--enable-opengl",
    "--enable-slirp",
    "--disable-gtk",
    "--disable-docs",
    "--enable-tools",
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


def validate_build_dependencies() -> int:

    # O host Linux usa o toolchain nativo validado durante o primeiro build.
    if os.name != "nt":
        return 0

    return validate_windows_build_dependencies()


def resolve_inside(root: Path, relative: object) -> Path:

    if not isinstance(relative, str) or not relative:
        raise ValueError("overlay path must be a non-empty string")

    root = root.resolve()
    candidate = (root / relative).resolve()
    candidate.relative_to(root)

    return candidate


def validate_applied_overlay() -> None:

    # A configuração só pode reutilizar fontes idênticos aos arquivos do overlay.
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("overlay manifest must be an object")

    entries = manifest.get("files")
    if not isinstance(entries, list):
        raise ValueError("overlay manifest files must be an array")

    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"overlay file entry {index} must be an object")

        source = resolve_inside(OVERLAY_PATH, entry.get("source"))
        destination = resolve_inside(WORKTREE_PATH, entry.get("destination"))

        if not source.is_file() or not destination.is_file():
            raise ValueError(f"QEMU overlay file {index} is not applied")

        if not filecmp.cmp(source, destination, shallow=False):
            raise ValueError(f"QEMU overlay file {index} does not match its source")


def main() -> int:

    if not CONFIGURE_PATH.is_file():
        return fail(
            "prepared QEMU worktree was not found; "
            "run scripts/setup_qemu_worktree.py first"
        )

    try:
        validate_applied_overlay()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return fail(
            f"prepared QEMU worktree does not contain the expected overlay: {error}; "
            "run scripts/clean_qemu_worktree.py and "
            "scripts/setup_qemu_worktree.py"
        )

    if validate_build_dependencies() != 0:
        return 1

    build_file = BUILD_PATH / "build.ninja"
    signature = BUILD_PATH / "kurumi-configure.json"
    expected = list(CONFIGURE_ARGUMENTS)
    try:
        previous = json.loads(signature.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = None
    if build_file.is_file() and previous == expected:
        print(f"[OK] QEMU build is already configured at {BUILD_PATH}")
        return 0

    BUILD_PATH.mkdir(parents=True, exist_ok=True)

    try:
        signature.unlink(missing_ok=True)
        command = configure_command()
        subprocess.run(command, cwd=BUILD_PATH, check=True)
    except (FileNotFoundError, OSError, subprocess.CalledProcessError) as error:
        return fail(str(error))

    if not build_file.is_file():
        return fail("configure completed without creating build.ninja")
    try:
        signature.write_text(json.dumps(expected), encoding="utf-8")
    except OSError as error:
        return fail(f"cannot save QEMU configuration signature: {error}")

    print(f"[OK] QEMU build configured at {BUILD_PATH}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
