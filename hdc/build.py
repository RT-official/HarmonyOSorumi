#!/usr/bin/env python3
"""Fetch and build the official OpenHarmony 5.1 HDC host client."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path


HDC_TAG = "OpenHarmony-v5.1.0-Release"
HDC_COMMIT = "be2e6579c418dc500ca30eec069b6e5327034b99"

ROOT = Path(__file__).resolve().parent
WORK_ROOT = ROOT / "work"
SOURCE_ROOT = WORK_ROOT / "openharmony"

REPOSITORIES = {

    "developtools/hdc": (

        "https://gitee.com/openharmony/developtools_hdc.git",
        "https://github.com/openharmony/developtools_hdc.git",

    ),
    "third_party/libuv": (

        "https://gitee.com/openharmony/third_party_libuv.git",
        "https://github.com/openharmony/third_party_libuv.git",

    ),
    "third_party/openssl": (

        "https://gitee.com/openharmony/third_party_openssl.git",
        "https://github.com/openharmony/third_party_openssl.git",

    ),
    "third_party/bounds_checking_function": (

        "https://gitee.com/openharmony/third_party_bounds_checking_function.git",
        "https://github.com/openharmony/third_party_bounds_checking_function.git",

    ),
    "third_party/lz4": (

        "https://gitee.com/openharmony/third_party_lz4.git",
        "https://github.com/openharmony/third_party_lz4.git",

    ),

}


class HdcBuildError(RuntimeError):
    """Indica que os fontes oficiais não puderam ser preparados."""


def run(command: list[str], cwd: Path | None = None) -> None:

    print("+", subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)


def output(command: list[str], cwd: Path | None = None) -> str:

    return subprocess.check_output(command, cwd=cwd, text=True).strip()


def require_program(name: str) -> None:

    if shutil.which(name) is None:

        raise HdcBuildError(f"required program was not found in PATH: {name}")


def clone_repository(relative: str, urls: tuple[str, str], force: bool) -> None:

    destination = SOURCE_ROOT / relative

    if destination.exists() and not (destination / ".git").is_dir():

        raise HdcBuildError(f"existing path is not a Git checkout: {destination}")

    if destination.exists():

        if force:

            run(["git", "fetch", "--tags", "origin"], cwd=destination)

        run(["git", "checkout", "--detach", HDC_TAG], cwd=destination)

        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []

    for url in urls:

        try:

            run(

                [

                    "git",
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

    if revision != HDC_COMMIT:

        raise HdcBuildError(f"unexpected HDC revision {revision}; expected {HDC_COMMIT}")

    print(f"[OK] Official HDC source prepared at {hdc}")


def create_parser() -> argparse.ArgumentParser:

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(

        "--force-fetch",
        action="store_true",
        help="fetch tags again before selecting the pinned release",

    )

    return parser


def main(arguments: list[str] | None = None) -> int:

    parsed = create_parser().parse_args(arguments)

    try:

        prepare_sources(parsed.force_fetch)

    except (HdcBuildError, OSError, subprocess.CalledProcessError) as error:

        print(f"[X] HDC source preparation failed: {error}", file=sys.stderr)

        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
