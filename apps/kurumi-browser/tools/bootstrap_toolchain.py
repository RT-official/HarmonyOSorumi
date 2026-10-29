from __future__ import annotations

import argparse
import hashlib
import shutil
import stat
import sys
import tarfile
import zipfile
from pathlib import Path

from toolchain import TOOLCHAIN_ROOT, discover_toolchain, save_local_toolchain


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def extract_zip(archive: Path, destination: Path) -> None:
    destination_root = destination.resolve()

    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            target = (destination / member.filename).resolve()

            if target != destination_root and destination_root not in target.parents:
                raise RuntimeError(f"unsafe archive member: {member.filename}")

            mode = member.external_attr >> 16
            if stat.S_ISLNK(mode):
                link_value = package.read(member).decode("utf-8")
                link_target = Path(link_value)
                resolved_target = (target.parent / link_target).resolve()

                if link_target.is_absolute() or (
                    resolved_target != destination_root and destination_root not in resolved_target.parents
                ):
                    raise RuntimeError(f"unsafe symbolic link: {member.filename} -> {link_value}")

                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(link_value)
                continue

            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue

            target.parent.mkdir(parents=True, exist_ok=True)
            with package.open(member) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)

            if mode:
                target.chmod(mode & 0o777)


def extract_tar(archive: Path, destination: Path) -> None:
    with tarfile.open(archive) as package:
        package.extractall(destination, filter="data")


def is_supported_archive(archive: Path) -> bool:
    return zipfile.is_zipfile(archive) or tarfile.is_tarfile(archive)


def extract_archive(archive: Path, destination: Path) -> None:
    if zipfile.is_zipfile(archive):
        extract_zip(archive, destination)
        return
    if tarfile.is_tarfile(archive):
        extract_tar(archive, destination)
        return
    raise RuntimeError(f"unsupported archive format: {archive}")


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Install HarmonyOS command-line tools inside this project.",
    )
    parser.add_argument(
        "archives",
        type=Path,
        nargs="+",
        help="command-line tools archive followed by optional local runtime archives",
    )
    parser.add_argument("--sha256", help="expected SHA-256 of the first archive")
    return parser.parse_args()


def main() -> int:
    options = arguments()
    archives = [path.expanduser().resolve() for path in options.archives]

    for archive in archives:
        if not archive.is_file():
            print(f"[X] archive not found: {archive}", file=sys.stderr)
            return 1
        if not is_supported_archive(archive):
            print(f"[X] unsupported archive format: {archive}", file=sys.stderr)
            return 1

    archive_digests = [sha256(archive) for archive in archives]
    if options.sha256 and archive_digests[0].casefold() != options.sha256.casefold():
        print(
            f"[X] SHA-256 mismatch: expected {options.sha256}, found {archive_digests[0]}",
            file=sys.stderr,
        )
        return 1

    digest = hashlib.sha256("\n".join(archive_digests).encode("ascii")).hexdigest()

    package_root = TOOLCHAIN_ROOT / "packages" / digest[:16]
    temporary = package_root.with_name(f".{package_root.name}.partial")

    try:
        if not package_root.is_dir():
            if temporary.exists():
                shutil.rmtree(temporary)
            temporary.mkdir(parents=True)
            for archive in archives:
                extract_archive(archive, temporary)
            temporary.replace(package_root)

        toolchain = discover_toolchain(package_root)
        missing_runtimes = [
            name
            for name, executable in (("Node.js", toolchain.node), ("Java", toolchain.java))
            if executable is None
        ]
        if missing_runtimes:
            raise RuntimeError(
                "the project-local toolchain is missing "
                f"{', '.join(missing_runtimes)}; provide additional runtime ZIPs"
            )
        save_local_toolchain(toolchain, digest)
    except (OSError, RuntimeError, tarfile.TarError, zipfile.BadZipFile) as error:
        if temporary.exists():
            shutil.rmtree(temporary)
        print(f"[X] unable to install the toolchain: {error}", file=sys.stderr)
        return 1

    print(f"[OK] local toolchain: {package_root}")
    print(f"[OK] Hvigor: {toolchain.hvigorw}")
    print(f"[OK] Node: {toolchain.node or 'not bundled'}")
    print(f"[OK] Java: {toolchain.java or 'not bundled'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
