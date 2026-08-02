from __future__ import annotations

import hashlib
import json
import os
import string
import sys
from pathlib import Path

from validate_qemu_base import (
    MANIFEST_PATH,
    QEMU_PATH,
    ROOT,
    main as validate_qemu_base,
)


OVERLAY_PATH = ROOT / "qemu-overlay"


class OverlayValidationError(Exception):
    pass


def fail(message: str) -> int:
    print(f"[X] QEMU overlay validation failed: {message}", file=sys.stderr)
    return 1


def resolve_inside(root: Path, value: object, field: str) -> Path:
    if not isinstance(value, str) or not value:
        raise OverlayValidationError(f"missing {field}")

    relative = Path(value)
    if relative.is_absolute():
        raise OverlayValidationError(f"{field} must be relative: {value}")

    root = root.resolve()
    candidate = (root / relative).resolve()

    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise OverlayValidationError(
            f"{field} escapes its root directory: {value}"
        ) from error

    return candidate


def validate_sha256(value: object) -> None:
    if not isinstance(value, str) or len(value) != 64:
        raise OverlayValidationError("invalid upstream_sha256")

    invalid_character = any(
        character not in string.hexdigits for character in value
    )
    if value != value.lower() or invalid_character:
        raise OverlayValidationError("invalid upstream_sha256")


def calculate_sha256(path: Path) -> str:
    digest = hashlib.sha256()

    try:
        with path.open("rb") as source_file:
            for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as error:
        raise OverlayValidationError(
            f"cannot read replace destination: {path}"
        ) from error

    return digest.hexdigest()


def validate_entry(
    entry: object,
    index: int,
    destinations: set[str],
) -> None:
    if not isinstance(entry, dict):
        raise OverlayValidationError(f"file entry {index} must be an object")

    operation = entry.get("operation")
    if operation not in {"new", "replace"}:
        raise OverlayValidationError(
            f"file entry {index} has unsupported operation: {operation}"
        )

    allowed_keys = {"operation", "source", "destination"}
    if operation == "replace":
        allowed_keys.add("upstream_sha256")

    unknown_keys = set(entry) - allowed_keys
    if unknown_keys:
        names = ", ".join(sorted(unknown_keys))
        raise OverlayValidationError(
            f"file entry {index} has unknown fields: {names}"
        )

    source_value = entry.get("source")
    source = resolve_inside(OVERLAY_PATH, source_value, "source")

    if not isinstance(source_value, str):
        raise OverlayValidationError(f"file entry {index} has invalid source")

    source_parts = Path(source_value).parts
    if not source_parts or source_parts[0] != operation:
        raise OverlayValidationError(
            f"file entry {index} source must start with {operation}/"
        )

    if not source.is_file():
        raise OverlayValidationError(
            f"file entry {index} source does not exist: {source_value}"
        )

    destination_value = entry.get("destination")
    destination = resolve_inside(QEMU_PATH, destination_value, "destination")
    destination_key = os.path.normcase(str(destination))

    if destination_key in destinations:
        raise OverlayValidationError(
            f"file entry {index} duplicates destination: {destination_value}"
        )

    destinations.add(destination_key)

    if operation == "new":
        if destination.exists():
            raise OverlayValidationError(
                f"new destination already exists: {destination_value}"
            )
        return

    if not destination.is_file():
        raise OverlayValidationError(
            f"replace destination does not exist: {destination_value}"
        )

    upstream_sha256 = entry.get("upstream_sha256")
    validate_sha256(upstream_sha256)

    actual_sha256 = calculate_sha256(destination)
    if actual_sha256 != upstream_sha256:
        raise OverlayValidationError(
            f"replace destination hash mismatch: {destination_value}; "
            f"expected {upstream_sha256}, found {actual_sha256}"
        )


def main() -> int:
    if validate_qemu_base() != 0:
        return 1

    try:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return fail(f"cannot read overlay manifest: {error}")

    entries = manifest.get("files")
    if not isinstance(entries, list):
        return fail("manifest files must be an array")

    destinations: set[str] = set()

    try:
        for index, entry in enumerate(entries):
            validate_entry(entry, index, destinations)
    except OverlayValidationError as error:
        return fail(str(error))

    print(f"[OK] QEMU overlay validated with {len(entries)} file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
