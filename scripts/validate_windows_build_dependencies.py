from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass


EXPECTED_MSYSTEM = "MINGW64"


@dataclass(frozen=True)
class Dependency:

    name: str
    commands: tuple[str, ...]
    version_arguments: tuple[str, ...]


COMPILER_DEPENDENCY = Dependency(
    "MinGW compiler",
    ("cc", "gcc"),
    ("--version",),
)


DEPENDENCIES = (

    Dependency("Bash", ("bash",), ("--version",)),
    Dependency("Ninja", ("ninja",), ("--version",)),
    Dependency("Meson", ("meson",), ("--version",)),
    Dependency("Perl", ("perl",), ("--version",)),
    Dependency("pkg-config", ("pkg-config",), ("--version",)),
    COMPILER_DEPENDENCY,

)


def fail(message: str) -> int:

    print(f"[X] Windows build dependency validation failed: {message}", file=sys.stderr)

    return 1


def resolve_dependency(dependency: Dependency) -> str:

    for command in dependency.commands:
        executable = shutil.which(command)
        if executable is not None:
            return executable

    commands = ", ".join(dependency.commands)
    raise FileNotFoundError(f"{dependency.name} was not found in PATH ({commands})")


def validate_dependency(dependency: Dependency) -> str:

    executable = resolve_dependency(dependency)

    subprocess.run(
        [executable, *dependency.version_arguments],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    return executable


def validate_compiler_target(executable: str) -> str:

    result = subprocess.run(
        [executable, "-dumpmachine"],
        check=True,
        capture_output=True,
        text=True,
    )

    target = result.stdout.strip().lower()
    windows_target = "mingw" in target or "windows" in target

    if not target.startswith("x86_64-") or not windows_target:
        raise RuntimeError(
            f"compiler does not target 64-bit Windows: {target or 'unknown'}"
        )

    return target


def main() -> int:

    if os.name != "nt":
        return fail("this validation must run on Windows")

    # O MSYSTEM identifica o shell MinGW responsável pelo toolchain nativo.
    msystem = os.environ.get("MSYSTEM", "").upper()
    if msystem != EXPECTED_MSYSTEM:
        return fail(f"run this command from an MSYS2 {EXPECTED_MSYSTEM} shell")

    try:
        resolved = [
            (dependency, validate_dependency(dependency))
            for dependency in DEPENDENCIES
        ]

        compiler = dict(resolved)[COMPILER_DEPENDENCY]
        compiler_target = validate_compiler_target(compiler)
    except (
        FileNotFoundError,
        OSError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as error:
        return fail(str(error))

    print(f"[OK] MSYS2 {msystem} build environment validated")

    for dependency, executable in resolved:
        print(f"[OK] {dependency.name}: {executable}")

    print(f"[OK] MinGW target: {compiler_target}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
