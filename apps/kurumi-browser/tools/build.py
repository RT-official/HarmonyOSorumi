from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from signing import sign_hap
from toolchain import load_local_toolchain


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = ROOT.parents[1]
PUBLISHED_HAP = REPOSITORY_ROOT / "assets" / "browser" / "KurumiBrowser.hap"


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build Kurumi Browser with the project-local toolchain.")
    parser.add_argument(
        "--no-publish",
        action="store_true",
        help="keep the HAP only in the module output directory",
    )
    return parser.parse_args()


def main() -> int:
    options = arguments()

    try:
        toolchain = load_local_toolchain()
    except (OSError, RuntimeError, ValueError) as error:
        print(f"[X] unable to load the local toolchain: {error}", file=sys.stderr)
        return 1

    if toolchain is None:
        print(
            "[X] the project-local toolchain was not found. Run "
            "tools/bootstrap_toolchain.py with an official HarmonyOS "
            "command-line tools archive.",
            file=sys.stderr,
        )
        return 1

    try:
        command = toolchain.hvigor_command()
        environment = toolchain.environment()
    except RuntimeError as error:
        print(f"[X] {error}", file=sys.stderr)
        return 1

    result = subprocess.run(
        [
            *command,
            "assembleHap",
            "--mode",
            "module",
            "-p",
            "module=entry@default",
            "-p",
            "product=default",
            "-p",
            "buildMode=debug",
            "--no-daemon",
        ],
        cwd=ROOT,
        env=environment,
        check=False,
    )

    if result.returncode != 0:
        return result.returncode

    output = ROOT / "entry" / "build" / "default" / "outputs" / "default"
    artifacts = sorted(
        output.glob("*.hap"),
        key=lambda artifact: ("signed" not in artifact.name.casefold(), artifact.name.casefold()),
    ) if output.is_dir() else []

    if not artifacts:
        print(f"[X] build completed without a HAP in {output}", file=sys.stderr)
        return 1

    unsigned = next((artifact for artifact in artifacts if "unsigned" in artifact.name.casefold()), None)
    if unsigned is not None:
        destination = output / "entry-default-signed.hap"
        try:
            sign_hap(unsigned, destination, toolchain)
        except (OSError, RuntimeError, ValueError) as error:
            print(f"[X] unable to sign the HAP: {error}", file=sys.stderr)
            return 1
        artifacts = [destination, *[artifact for artifact in artifacts if artifact != destination]]

    signed = [artifact for artifact in artifacts if "unsigned" not in artifact.name.casefold()]
    if not signed:
        print("[X] build completed without a signed HAP", file=sys.stderr)
        return 1

    for artifact in artifacts:
        print(f"[OK] {artifact}")

    if not options.no_publish:
        PUBLISHED_HAP.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(signed[0], PUBLISHED_HAP)
        print(f"[OK] published {PUBLISHED_HAP}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
