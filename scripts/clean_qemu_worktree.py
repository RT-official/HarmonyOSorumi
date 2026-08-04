from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from prepare_qemu_worktree import WORKTREE_PATH, run_git
from validate_qemu_base import MANIFEST_PATH
from validate_qemu_overlay import OVERLAY_PATH


class WorktreeCleanupError(Exception):
    pass


def fail(message: str) -> int:
    print(f"[X] QEMU worktree cleanup failed: {message}", file=sys.stderr)
    return 1


def normalize_path(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def registered_worktrees() -> set[str]:
    output = run_git("worktree", "list", "--porcelain")
    worktrees: set[str] = set()

    for line in output.splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree "))
            worktrees.add(normalize_path(path))

    return worktrees


def worktree_status() -> bytes:
    result = subprocess.run(
        [
            "git",
            "-C",
            str(WORKTREE_PATH),
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
        ],
        check=True,
        capture_output=True,
    )
    return result.stdout


def parse_worktree_status(output: bytes) -> dict[str, str]:
    changes: dict[str, str] = {}

    for record in output.split(b"\0"):
        if not record:
            continue

        if len(record) < 4 or record[2:3] != b" ":
            raise WorktreeCleanupError("cannot parse generated worktree status")

        status = record[:2].decode("ascii", errors="replace")
        path = record[3:].decode("utf-8", errors="surrogateescape")

        if status[0] in {"R", "C"} or status[1] in {"R", "C"}:
            raise WorktreeCleanupError(
                "generated worktree contains renamed or copied files"
            )

        if path in changes:
            raise WorktreeCleanupError(f"duplicate worktree status path: {path}")

        changes[path] = status

    return changes


def resolve_inside(root: Path, value: object, field: str) -> Path:
    if not isinstance(value, str) or not value:
        raise WorktreeCleanupError(f"missing {field}")

    relative = Path(value)
    if relative.is_absolute():
        raise WorktreeCleanupError(f"{field} must be relative: {value}")

    root = root.resolve()
    candidate = (root / relative).resolve()

    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise WorktreeCleanupError(
            f"{field} escapes its root directory: {value}"
        ) from error

    return candidate


def calculate_sha256(path: Path) -> str:
    digest = hashlib.sha256()

    try:
        with path.open("rb") as source_file:
            for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as error:
        raise WorktreeCleanupError(f"cannot read generated file: {path}") from error

    return digest.hexdigest()


def load_overlay_entries() -> list[object]:
    try:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise WorktreeCleanupError(
            f"cannot read overlay manifest: {error}"
        ) from error

    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise WorktreeCleanupError("manifest files must be an array")

    return manifest["files"]


def validate_generated_changes(
    changes: dict[str, str],
    entries: list[object],
) -> None:
    overlay_files: dict[str, tuple[str, Path, Path]] = {}

    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise WorktreeCleanupError(f"file entry {index} must be an object")

        operation = entry.get("operation")
        if operation not in {"new", "replace"}:
            raise WorktreeCleanupError(
                f"file entry {index} has unsupported operation: {operation}"
            )

        source = resolve_inside(OVERLAY_PATH, entry.get("source"), "source")
        destination = resolve_inside(
            WORKTREE_PATH,
            entry.get("destination"),
            "destination",
        )
        destination_key = destination.relative_to(WORKTREE_PATH.resolve()).as_posix()

        if destination_key in overlay_files:
            raise WorktreeCleanupError(
                f"duplicate overlay destination: {destination_key}"
            )

        overlay_files[destination_key] = (operation, source, destination)

    for path, status in changes.items():
        overlay_file = overlay_files.get(path)
        if overlay_file is None:
            raise WorktreeCleanupError(
                f"generated worktree contains an unexpected change: {path}"
            )

        operation, source, destination = overlay_file

        if not source.is_file() or not destination.is_file():
            raise WorktreeCleanupError(f"generated overlay file is missing: {path}")

        if calculate_sha256(source) != calculate_sha256(destination):
            raise WorktreeCleanupError(
                f"generated overlay file was modified: {path}"
            )

        expected_status = "??" if operation == "new" else " M"
        if status != expected_status:
            raise WorktreeCleanupError(
                f"unexpected status for {path}: expected {expected_status}, "
                f"found {status}"
            )


def main() -> int:
    try:
        worktrees = registered_worktrees()
    except subprocess.CalledProcessError as error:
        return fail(f"cannot inspect registered worktrees: {error}")

    expected_path = normalize_path(WORKTREE_PATH)

    if not WORKTREE_PATH.exists():
        try:
            run_git("worktree", "prune")
        except subprocess.CalledProcessError as error:
            return fail(f"cannot prune stale worktrees: {error}")

        print(f"[OK] QEMU worktree is already absent: {WORKTREE_PATH}")
        return 0

    if expected_path not in worktrees:
        return fail(
            f"destination is not a registered QEMU worktree: {WORKTREE_PATH}"
        )

    try:
        status = worktree_status()
    except subprocess.CalledProcessError as error:
        return fail(f"cannot inspect generated worktree: {error}")

    if status:
        try:
            changes = parse_worktree_status(status)
            validate_generated_changes(changes, load_overlay_entries())
        except WorktreeCleanupError as error:
            return fail(str(error))

    try:
        # Submodules inicializados exigem --force mesmo em um worktree limpo.
        arguments = ["worktree", "remove", "--force", str(WORKTREE_PATH)]
        run_git(*arguments)
        run_git("worktree", "prune")
    except subprocess.CalledProcessError as error:
        return fail(f"cannot remove generated worktree: {error}")

    if WORKTREE_PATH.exists():
        return fail(f"destination still exists after cleanup: {WORKTREE_PATH}")

    print(f"[OK] QEMU worktree removed from {WORKTREE_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
