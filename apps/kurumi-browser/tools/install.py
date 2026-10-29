from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = ROOT.parents[1]
PUBLISHED_HAP = REPOSITORY / "assets" / "browser" / "KurumiBrowser.hap"
BUNDLE = "io.github.keowu.kurumibrowser"
MODULE = "entry"
ABILITY = "MainAbility"
GUEST_HAP = "/data/local/tmp/kurumi-browser.hap"


def hdc_binary() -> Path | None:
    configured = os.environ.get("HARMONY_HDC", "").strip()

    if configured:
        candidate = Path(configured).expanduser().resolve()

        if candidate.is_file():
            return candidate

    platform_name = "windows" if os.name == "nt" else "linux"
    executable_name = "hdc.exe" if os.name == "nt" else "hdc"
    bundled = REPOSITORY / "hdc" / "bin" / platform_name / executable_name

    if bundled.is_file():
        return bundled

    discovered = shutil.which("hdc")
    return Path(discovered).resolve() if discovered is not None else None


def built_hap() -> Path | None:
    if PUBLISHED_HAP.is_file():
        return PUBLISHED_HAP

    output = ROOT / "entry" / "build" / "default" / "outputs" / "default"
    artifacts = sorted(output.glob("*.hap")) if output.is_dir() else []

    if not artifacts:
        return None

    signed = [artifact for artifact in artifacts if "signed" in artifact.name.casefold()]
    return signed[-1] if signed else artifacts[-1]


def run(command: list[str], timeout: float) -> None:
    result = subprocess.run(
        command,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
    )
    output = result.stdout.strip()

    if output:
        print(output)

    reported_error = any(
        line.strip().casefold().startswith(("error:", "[fail]"))
        for line in output.splitlines()
    )

    if result.returncode != 0 or reported_error:
        details = output or f"command failed with exit code {result.returncode}"
        raise RuntimeError(details)


def parser() -> argparse.ArgumentParser:
    arguments = argparse.ArgumentParser(description="Install Kurumi Browser in HarmonyOS")
    arguments.add_argument("--hap", type=Path, help="signed HAP to install")
    arguments.add_argument("--target", default="127.0.0.1:8711", help="HDC target")
    arguments.add_argument("--timeout", type=float, default=180, help="command timeout in seconds")
    return arguments


def main() -> int:
    arguments = parser().parse_args()
    binary = hdc_binary()

    if binary is None:
        print("[X] HDC was not found. Set HARMONY_HDC to its path.", file=sys.stderr)
        return 1

    artifact = arguments.hap.expanduser().resolve() if arguments.hap else built_hap()

    if artifact is None or not artifact.is_file():
        print("[X] no HAP was found; build the application first or pass --hap.", file=sys.stderr)
        return 1

    prefix = [str(binary), "-t", arguments.target]

    try:
        run([*prefix, "file", "send", str(artifact), GUEST_HAP], arguments.timeout)
        run([*prefix, "shell", "bm", "install", "-p", GUEST_HAP], arguments.timeout)
        run(
            [
                *prefix,
                "shell",
                "aa",
                "start",
                "-a",
                ABILITY,
                "-b",
                BUNDLE,
                "-m",
                MODULE,
            ],
            arguments.timeout,
        )
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
        print(f"[X] unable to install Kurumi Browser: {error}", file=sys.stderr)
        return 1

    print(f"[OK] Kurumi Browser started from {artifact}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
