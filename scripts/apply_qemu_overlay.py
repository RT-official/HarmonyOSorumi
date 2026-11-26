from __future__ import annotations

import json
import filecmp
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from prepare_qemu_worktree import WORKTREE_PATH, run_git
from validate_qemu_base import MANIFEST_PATH
from validate_qemu_overlay import (
    OVERLAY_PATH,
    main as validate_qemu_overlay,
)


class OverlayApplyError(Exception):
    pass


def fail(message: str) -> int:
    print(f"[X] QEMU overlay application failed: {message}", file=sys.stderr)
    return 1


def normalize_path(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def run_worktree_git(*arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(WORKTREE_PATH), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def registered_worktrees() -> set[str]:
    output = run_git("worktree", "list", "--porcelain")
    worktrees: set[str] = set()

    for line in output.splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree "))
            worktrees.add(normalize_path(path))

    return worktrees


def load_manifest() -> dict[str, object]:
    try:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise OverlayApplyError(f"cannot read overlay manifest: {error}") from error

    if not isinstance(manifest, dict):
        raise OverlayApplyError("overlay manifest must be an object")

    return manifest


def validate_worktree(expected_commit: str, entries: list[dict] | None = None) -> bool:
    if not WORKTREE_PATH.is_dir():
        raise OverlayApplyError(
            f"generated QEMU worktree does not exist: {WORKTREE_PATH}"
        )

    try:
        worktrees = registered_worktrees()
        actual_commit = run_worktree_git("rev-parse", "HEAD")
        status = run_worktree_git("status", "--porcelain")
    except subprocess.CalledProcessError as error:
        raise OverlayApplyError(
            f"cannot inspect generated QEMU worktree: {error}"
        ) from error

    if normalize_path(WORKTREE_PATH) not in worktrees:
        raise OverlayApplyError(
            f"destination is not a registered QEMU worktree: {WORKTREE_PATH}"
        )

    if actual_commit != expected_commit:
        raise OverlayApplyError(
            f"worktree commit mismatch: expected {expected_commit}, "
            f"found {actual_commit}"
        )

    if status:
        if entries is not None:
            expected = {entry['destination'] for entry in entries}
            changed = set(run_worktree_git('diff', '--name-only', '--no-renames', '-z', 'HEAD').split('\0')) - {''}
            untracked = set(run_worktree_git('ls-files', '--others', '--exclude-standard', '-z').split('\0')) - {''}
            if changed | untracked <= expected and all(
                (source := resolve_inside(OVERLAY_PATH, entry['source'], 'source')).is_file()
                and (destination := resolve_inside(WORKTREE_PATH, entry['destination'], 'destination')).is_file()
                and not destination.is_symlink()
                and filecmp.cmp(source, destination, shallow=False)
                and (os.name == 'nt' or source.stat().st_mode & 0o111 == destination.stat().st_mode & 0o111)
                for entry in entries
            ):
                return True
        raise OverlayApplyError("generated QEMU worktree contains local modifications")
    return False


def resolve_inside(root: Path, value: object, field: str) -> Path:
    if not isinstance(value, str) or not value:
        raise OverlayApplyError(f"missing {field}")

    relative = Path(value)
    if relative.is_absolute():
        raise OverlayApplyError(f"{field} must be relative: {value}")

    root = root.resolve()
    candidate = (root / relative).resolve()

    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise OverlayApplyError(
            f"{field} escapes its root directory: {value}"
        ) from error

    return candidate


def prepare_copies(entries: object) -> list[tuple[Path, Path]]:
    if not isinstance(entries, list):
        raise OverlayApplyError("manifest files must be an array")

    copies: list[tuple[Path, Path]] = []

    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise OverlayApplyError(f"file entry {index} must be an object")

        source = resolve_inside(OVERLAY_PATH, entry.get("source"), "source")
        destination = resolve_inside(
            WORKTREE_PATH,
            entry.get("destination"),
            "destination",
        )
        operation = entry.get("operation")

        if not source.is_file():
            raise OverlayApplyError(f"source does not exist: {source}")

        if operation == "new" and destination.exists():
            raise OverlayApplyError(f"new destination already exists: {destination}")

        if operation == "replace" and not destination.is_file():
            raise OverlayApplyError(
                f"replace destination does not exist: {destination}"
            )

        copies.append((source, destination))

    return copies


def remove_empty_parents(path: Path) -> None:
    worktree = WORKTREE_PATH.resolve()
    parent = path.parent

    while parent != worktree:
        try:
            parent.rmdir()
        except OSError:
            return

        parent = parent.parent


def restore_files(backups: list[tuple[Path, Path | None]]) -> None:
    failures: list[str] = []

    for destination, backup in reversed(backups):
        try:
            if backup is None:
                if destination.exists() or destination.is_symlink():
                    destination.unlink()
                remove_empty_parents(destination)
                continue

            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, destination)
        except OSError as error:
            failures.append(f"{destination}: {error}")

    if failures:
        details = "; ".join(failures)
        raise OverlayApplyError(f"cannot roll back overlay files: {details}")


def copy_files(copies: list[tuple[Path, Path]]) -> None:
    with tempfile.TemporaryDirectory(prefix="harmony-qemu-overlay-") as temporary:
        backup_directory = Path(temporary)
        backups: list[tuple[Path, Path | None]] = []

        try:
            for index, (_, destination) in enumerate(copies):
                backup = None
                if destination.exists():
                    backup = backup_directory / str(index)
                    shutil.copy2(destination, backup)

                backups.append((destination, backup))
        except OSError as error:
            raise OverlayApplyError(
                f"cannot prepare overlay rollback: {error}"
            ) from error

        try:
            for source, destination in copies:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)

                # O Meson precisa observar a aplicação após o build.ninja atual.
                destination.touch()
        except OSError as error:
            try:
                restore_files(backups)
            except OverlayApplyError as rollback_error:
                raise OverlayApplyError(
                    f"overlay copy failed: {error}; {rollback_error}"
                ) from error

            raise OverlayApplyError(
                f"overlay copy failed and changes were rolled back: {error}"
            ) from error


def main() -> int:
    if validate_qemu_overlay() != 0:
        return 1

    try:
        manifest = load_manifest()
        qemu = manifest.get("qemu")
        if not isinstance(qemu, dict):
            raise OverlayApplyError("missing QEMU configuration")

        expected_commit = qemu.get("commit")
        if not isinstance(expected_commit, str):
            raise OverlayApplyError("missing QEMU commit")

        if validate_worktree(expected_commit, manifest.get('files')):
            print('[OK] QEMU overlay is already applied and unchanged')
            return 0
        copies = prepare_copies(manifest.get("files"))
        copy_files(copies)
    except (OSError, OverlayApplyError) as error:
        return fail(str(error))

    print(f"[OK] Applied {len(copies)} QEMU overlay file(s) to {WORKTREE_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
