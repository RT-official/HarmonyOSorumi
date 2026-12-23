#!/usr/bin/env python3
"""Fetch and build the official OpenHarmony 5.1 HDC host client."""

from __future__ import annotations

import argparse
import os
import platform
import shlex
import shutil
import subprocess
import sys
from pathlib import Path


HDC_TAG = "OpenHarmony-v5.1.0-Release"
HDC_COMMITS = (
    "4ee578e13fdeec038ff0c98931468db5c506f241",  # GitHub mirror
    "be2e6579c418dc500ca30eec069b6e5327034b99",  # Gitee
)

ROOT = Path(__file__).resolve().parent
WORK_ROOT = ROOT / "work"
SOURCE_ROOT = WORK_ROOT / "openharmony"
GENERATED_ROOT = WORK_ROOT / "generated"
OUTPUT_ROOT = ROOT / "bin"

WINDOWS_RUNTIME_LIBRARIES = (

    "libcrypto-3-x64.dll",
    "libgcc_s_seh-1.dll",
    "liblz4.dll",
    "libstdc++-6.dll",
    "libusb-1.0.dll",
    "libuv-1.dll",
    "libwinpthread-1.dll",

)

REPOSITORIES = {

    "developtools/hdc": (

        "https://github.com/openharmony/developtools_hdc.git",
        "https://gitee.com/openharmony/developtools_hdc.git",

    ),
    "third_party/libuv": (

        "https://github.com/openharmony/third_party_libuv.git",
        "https://gitee.com/openharmony/third_party_libuv.git",

    ),
    "third_party/openssl": (

        "https://github.com/openharmony/third_party_openssl.git",
        "https://gitee.com/openharmony/third_party_openssl.git",

    ),
    "third_party/bounds_checking_function": (

        "https://github.com/openharmony/third_party_bounds_checking_function.git",
        "https://gitee.com/openharmony/third_party_bounds_checking_function.git",

    ),
    "third_party/lz4": (

        "https://github.com/openharmony/third_party_lz4.git",
        "https://gitee.com/openharmony/third_party_lz4.git",

    ),

}


class HdcBuildError(RuntimeError):
    """Indica que os fontes oficiais não puderam ser preparados."""


def run(command: list[str], cwd: Path | None = None, *, env: dict[str, str] | None = None) -> None:

    jobs = os.environ.get("KURUMI_BUILD_JOBS")
    if jobs is not None and (not jobs.isascii() or not jobs.isdigit() or int(jobs) < 1):
        raise HdcBuildError("KURUMI_BUILD_JOBS must be a positive integer")
    print("+", subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True, env=env)


def run_public_git(arguments: list[str], cwd: Path | None = None) -> None:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="", SSH_ASKPASS="")
    run(["git", "-c", "credential.helper=", "-c", "core.askPass=", *arguments], cwd=cwd, env=env)


def output(command: list[str], cwd: Path | None = None) -> str:

    return subprocess.check_output(command, cwd=cwd, text=True).strip()


def require_program(name: str) -> None:

    if shutil.which(name) is None:

        raise HdcBuildError(f"required program was not found in PATH: {name}")


def require_programs(names: tuple[str, ...]) -> None:

    for name in names:

        require_program(name)


def clone_repository(relative: str, urls: tuple[str, str], force: bool) -> None:

    destination = SOURCE_ROOT / relative

    if destination.exists() and not (destination / ".git").is_dir():

        raise HdcBuildError(f"existing path is not a Git checkout: {destination}")

    if destination.exists():

        if force:

            run_public_git(["fetch", "--tags", "origin"], cwd=destination)

        run(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "checkout", "--detach", HDC_TAG], cwd=destination)

        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []

    for url in urls:

        try:

            run_public_git(

                [

                    "-c", "core.autocrlf=false", "-c", "core.eol=lf",
                    "clone",
                    "--depth",
                    "1",
                    "--branch",
                    HDC_TAG,
                    url,
                    str(destination),

                ]

            )

            return

        except subprocess.CalledProcessError as error:

            errors.append(f"{url}: exit {error.returncode}")

    raise HdcBuildError(f"unable to clone repository: {'; '.join(errors)}")


def prepare_sources(force: bool = False) -> None:
    """Baixa os componentes oficiais e confirma a revisão usada pelo guest."""

    require_program("git")

    for relative, urls in REPOSITORIES.items():

        clone_repository(relative, urls, force)

    hdc = SOURCE_ROOT / "developtools" / "hdc"
    revision = output(["git", "rev-parse", "HEAD"], cwd=hdc)

    if revision not in HDC_COMMITS:

        raise HdcBuildError(f"unexpected HDC revision {revision}; expected one of {', '.join(HDC_COMMITS)}")

    print(f"[OK] Official HDC source prepared at {hdc}")


def generate_protocol_hash() -> Path:
    """Executa o gerador oficial para manter cliente e daemon compatíveis."""

    hdc = SOURCE_ROOT / "developtools" / "hdc"
    generator = hdc / "scripts" / "hdc_hash_gen.py"

    if not generator.is_file():

        raise HdcBuildError("official HDC protocol hash generator was not found")

    GENERATED_ROOT.mkdir(parents=True, exist_ok=True)
    run(

        [

            sys.executable,
            str(generator),
            "-f",
            "hdc_hash_gen.h",
            "-i",
            str(hdc.resolve()) + os.sep,
            "-o",
            str(GENERATED_ROOT.resolve()) + os.sep,

        ]

    )
    header = GENERATED_ROOT / "hdc_hash_gen.h"

    if not header.is_file():

        raise HdcBuildError("official HDC protocol hash generator produced no header")

    return header


def replace_build_step(content: str, original: str, replacement: str) -> str:

    if original not in content:

        raise HdcBuildError(f"official Linux build step was not found: {original}")

    return content.replace(original, replacement, 1)


def build_linux() -> Path:
    """Compila o cliente host a partir dos fontes oficiais fixados."""

    require_programs(("bash", "cmake", "gcc", "g++", "git", "make", "perl"))

    if not Path("/usr/include/libusb-1.0").is_dir():

        raise HdcBuildError(
            "libusb headers were not found: install the libusb development package "
            "for your distribution"
        )

    hdc = SOURCE_ROOT / "developtools" / "hdc"
    generated = generate_protocol_hash().parent
    script_source = hdc / "scripts" / "build_standalone_linux_host.sh"

    if not script_source.is_file():

        raise HdcBuildError("official standalone Linux build script was not found")

    build_root = WORK_ROOT / "linux"
    build_root.mkdir(parents=True, exist_ok=True)
    script = build_root / "build_standalone_linux_host.sh"
    content = script_source.read_text(encoding="utf-8")
    replacements = (

        (

            'DEFINES="-DHDC_HOST -DHARMONY_PROJECT"',
            'DEFINES="-DHDC_HOST -DHARMONY_PROJECT -DHOST_LINUX '
            '-DHDC_SUPPORT_UART -DUSE_CONFIG_UV_THREADS -DSIZE_THREAD_POOL=128 '
            '-DOPENSSL_SUPPRESS_DEPRECATED "',

        ),
        (

            "./Configure no-shared linux-generic64 && make",
            './Configure no-shared no-tests linux-generic64 && make -j"${KURUMI_BUILD_JOBS:-$(nproc)}" build_libs',

        ),
        (

            "cmake . && make",
            'cmake . && make -j"${KURUMI_BUILD_JOBS:-$(nproc)}" uv_a && '
            "gcc -Isrc -Iinclude -c src/unix/log_unix.c src/unix/trace_unix.c && "
            "ar rcs libuv.a log_unix.o trace_unix.o",

        ),
        ("realpath libuv_a.a", "realpath libuv.a"),
        (

            "g++ ${DEFINES} ${CXXFLAGS} ${INCLUDES}",
            "g++ ${DEFINES} ${CXXFLAGS} -Isrc/common -Isrc/host "
            f"-I{shlex.quote(str(generated.resolve()))} ${{INCLUDES}}",

        ),

    )

    for original, replacement in replacements:

        content = replace_build_step(content, original, replacement)

    script.write_text(content, encoding="utf-8", newline="\n")
    script.chmod(0o755)
    run(["bash", str(script), str(SOURCE_ROOT)], cwd=build_root)
    built = build_root / "hdc"

    if not built.is_file():

        raise HdcBuildError("official Linux build did not produce hdc")

    destination = OUTPUT_ROOT / "linux" / "hdc"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built, destination)
    destination.chmod(0o755)
    run([str(destination), "-v"])

    return destination


def find_msys_bash() -> Path | None:

    configured_root = os.environ.get("MSYS2_ROOT")
    candidates = [

        Path(configured_root) / "usr" / "bin" / "bash.exe"
        if configured_root
        else None,
        Path("C:/msys64/usr/bin/bash.exe"),
        Path("C:/tools/msys64/usr/bin/bash.exe"),

    ]

    return next((path for path in candidates if path is not None and path.is_file()), None)


def install_windows_environment() -> Path:

    bash = find_msys_bash()

    if bash is not None:

        return bash

    require_program("winget")
    run(

        [

            "winget",
            "install",
            "--id",
            "MSYS2.MSYS2",
            "-e",
            "--accept-package-agreements",
            "--accept-source-agreements",

        ]

    )
    bash = find_msys_bash()

    if bash is None:

        raise HdcBuildError("MSYS2 installation completed but bash.exe was not found")

    return bash


def msys_path(bash: Path, path: Path) -> str:

    return output(

        [

            str(bash),
            "-lc",
            f"cygpath -u {shlex.quote(str(path.resolve()))}",

        ]

    )


def copy_windows_runtime(mingw_bin: Path, destination: Path) -> None:
    """Copia as dependencias necessarias para executar o HDC fora do MSYS2."""

    missing = [

        name for name in WINDOWS_RUNTIME_LIBRARIES if not (mingw_bin / name).is_file()

    ]

    if missing:

        raise HdcBuildError(

            "required Windows runtime libraries were not found: " + ", ".join(missing)

        )

    for name in WINDOWS_RUNTIME_LIBRARIES:

        shutil.copy2(mingw_bin / name, destination / name)


def build_windows(install_system: bool) -> Path:
    """Compila o cliente oficial usando o toolchain MinGW64 do MSYS2."""

    bash = install_windows_environment() if install_system else find_msys_bash()

    if bash is None:

        raise HdcBuildError("MSYS2 is required: use --install-system or set MSYS2_ROOT")

    packages = (

        "mingw-w64-x86_64-toolchain mingw-w64-x86_64-libusb "
        "mingw-w64-x86_64-libuv mingw-w64-x86_64-openssl "
        "mingw-w64-x86_64-lz4 make"

    )
    if os.environ.get("KURUMI_BUILD_DEPENDENCIES_READY") != "1":
        run([str(bash), "-lc", f"pacman -S --needed --noconfirm {packages}"])
    hdc = msys_path(bash, SOURCE_ROOT / "developtools" / "hdc")
    generated = msys_path(bash, generate_protocol_hash().parent)
    securec = msys_path(bash, SOURCE_ROOT / "third_party" / "bounds_checking_function")
    build_root = WORK_ROOT / "windows"
    build_root.mkdir(parents=True, exist_ok=True)
    build_directory = msys_path(bash, build_root)
    flags = (

        "-DHDC_HOST -DHARMONY_PROJECT -DHOST_MINGW -DHDC_SUPPORT_UART "
        "-DUSE_CONFIG_UV_THREADS -DSIZE_THREAD_POOL=128 "
        "-DOPENSSL_SUPPRESS_DEPRECATED -DWIN32_LEAN_AND_MEAN"

    )
    command = f"""
set -e
export PATH=/mingw64/bin:$PATH
cd {shlex.quote(build_directory)}
rm -f ./*.o hdc.exe
gcc -O2 -I{shlex.quote(securec + '/include')} -c {shlex.quote(securec)}/src/*.c
mapfile -d '' sources < <(find {shlex.quote(hdc + '/src/common')} {shlex.quote(hdc + '/src/host')} \\( -name '*.cpp' -o -name '*.c' \\) -print0)
g++ -std=c++17 -O2 {flags} \
  -I{shlex.quote(hdc + '/src')} -I{shlex.quote(hdc + '/src/common')} -I{shlex.quote(hdc + '/src/host')} -I{shlex.quote(generated)} -I{shlex.quote(securec + '/include')} \
  -I/mingw64/include -I/mingw64/include/libusb-1.0 \
  "${{sources[@]}}" ./*.o \
  -o hdc.exe -lusb-1.0 -luv -llz4 -lcrypto -lsetupapi -lws2_32 -liphlpapi \
  -luserenv -lpsapi -ldbghelp -lshlwapi -lpthread
./hdc.exe -v
"""
    run([str(bash), "-lc", command])
    built = build_root / "hdc.exe"

    if not built.is_file():

        raise HdcBuildError("official Windows build did not produce hdc.exe")

    destination = OUTPUT_ROOT / "windows" / "hdc.exe"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built, destination)
    mingw_bin = bash.parents[2] / "mingw64" / "bin"
    copy_windows_runtime(mingw_bin, destination.parent)

    return destination


def host_platform(requested: str) -> str:

    if requested != "auto":

        return requested

    system = platform.system().lower()

    if system in ("linux", "windows"):

        return system

    raise HdcBuildError(f"unsupported host platform: {platform.system()}")


def create_parser() -> argparse.ArgumentParser:

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(

        "action",
        nargs="?",
        choices=("prepare", "build", "all"),
        default="all",

    )
    parser.add_argument(

        "--force-fetch",
        action="store_true",
        help="fetch tags again before selecting the pinned release",

    )
    parser.add_argument(

        "--platform",
        choices=("auto", "linux", "windows"),
        default="auto",
        help="host platform used to build the native client",

    )
    parser.add_argument(

        "--install-system",
        action="store_true",
        help="install MSYS2 automatically when building on Windows",

    )

    return parser


def main(arguments: list[str] | None = None) -> int:

    parsed = create_parser().parse_args(arguments)

    try:

        selected_platform = host_platform(parsed.platform)

        if parsed.action in ("prepare", "all"):

            prepare_sources(parsed.force_fetch)

        if parsed.action in ("build", "all"):

            if not (SOURCE_ROOT / "developtools" / "hdc" / ".git").is_dir():

                prepare_sources(parsed.force_fetch)

            artifact = (

                build_linux()
                if selected_platform == "linux"
                else build_windows(parsed.install_system)

            )
            print(f"[OK] HDC artifact: {artifact}")

    except (HdcBuildError, OSError, subprocess.CalledProcessError) as error:

        print(f"[X] HDC build failed: {error}", file=sys.stderr)

        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
