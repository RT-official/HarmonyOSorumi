from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from prepare_qemu_worktree import QEMU_PATH, WORKTREE_PATH, run_git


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


def worktree_status() -> str:
    result = subprocess.run(
        ["git", "-C", str(WORKTREE_PATH), "status", "--porcelain"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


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
        return fail("generated worktree contains local modifications")

    try:
        run_git("worktree", "remove", str(WORKTREE_PATH))
        run_git("worktree", "prune")
    except subprocess.CalledProcessError as error:
        return fail(f"cannot remove generated worktree: {error}")

    if WORKTREE_PATH.exists():
        return fail(f"destination still exists after cleanup: {WORKTREE_PATH}")

    print(f"[OK] QEMU worktree removed from {WORKTREE_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
