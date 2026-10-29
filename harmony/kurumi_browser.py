from __future__ import annotations

import hashlib
from pathlib import Path

from harmony.hdc import (
    HdcCommandError,
    command_output,
    command_succeeded,
    connect_hdc,
    hdc_target,
    install_hdc_package,
    run_hdc,
)
from harmony.paths import ProjectPaths


KURUMI_BROWSER_BUNDLE = "io.github.keowu.kurumibrowser"
KURUMI_BROWSER_MARKER = "/data/local/tmp/kurumi-browser.sha256"


class KurumiBrowserPreparationError(RuntimeError):
    """Indica que o navegador distribuído não pôde ser preparado no guest."""


def package_digest(package: Path) -> str:
    digest = hashlib.sha256()

    with package.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)

    return digest.hexdigest()


def installed_package_digest(binary: Path, port: int, timeout: float = 30) -> str | None:
    connect_hdc(binary, port)
    command = (
        f"bm dump -n {KURUMI_BROWSER_BUNDLE}; "
        f"if test -f {KURUMI_BROWSER_MARKER}; then printf 'sha256='; "
        f"cat {KURUMI_BROWSER_MARKER}; printf '\\n'; fi"
    )
    result = run_hdc(
        binary,
        ["-t", hdc_target(port), "shell", command],
        timeout=timeout,
    )

    if "failed to get information" in command_output(result).casefold():
        return None

    if not command_succeeded(result):
        details = command_output(result) or f"exit code {result.returncode}"
        raise HdcCommandError(f"[X] unable to inspect Kurumi Browser: {details}")

    output = command_output(result)
    if (
        f"{KURUMI_BROWSER_BUNDLE}:" not in output
        and f'"bundleName": "{KURUMI_BROWSER_BUNDLE}"' not in output
    ):
        return None

    values: dict[str, str] = {}
    for line in output.splitlines():
        key, separator, value = line.partition("=")
        if separator:
            values[key.strip()] = value.strip()

    return values.get("sha256")


def ensure_kurumi_browser(
    paths: ProjectPaths,
    binary: Path,
    port: int,
    install_timeout: float = 180,
) -> bool:
    package = paths.kurumi_browser_hap

    if not package.is_file():
        raise KurumiBrowserPreparationError(f"[X] Kurumi Browser package not found: {package}")

    try:
        digest = package_digest(package)

        if installed_package_digest(binary, port) == digest:
            return False

        install_hdc_package(binary, port, package, timeout=install_timeout)
        marker = run_hdc(
            binary,
            [
                "-t",
                hdc_target(port),
                "shell",
                f"printf '%s' '{digest}' > {KURUMI_BROWSER_MARKER}",
            ],
            timeout=30,
        )
        if not command_succeeded(marker):
            details = command_output(marker) or f"exit code {marker.returncode}"
            raise HdcCommandError(f"[X] unable to record Kurumi Browser version: {details}")
    except (HdcCommandError, OSError) as error:
        raise KurumiBrowserPreparationError(f"[X] unable to install Kurumi Browser: {error}") from error

    return True
