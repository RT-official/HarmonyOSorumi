from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from validate_qemu_base import (
    MANIFEST_PATH,
    QEMU_PATH,
    ROOT,
    main as validate_qemu_base,
)


WORKTREE_PATH = ROOT / "workspace" / "qemu-7.1"


def fail(message: str) -> int:
    print(f"[X] QEMU worktree preparation failed: {message}", file=sys.stderr)
    return 1


def run_git(*arguments: str) -> str:
    result = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-C", str(QEMU_PATH), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def load_qemu_commit() -> str:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return manifest["qemu"]["commit"]


def main() -> int:
    if validate_qemu_base() != 0:
        return 1

    try:
        expected_commit = load_qemu_commit()
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
        return fail(f"cannot load QEMU commit: {error}")

    if WORKTREE_PATH.exists():
        return fail(f"destination already exists: {WORKTREE_PATH}")

    WORKTREE_PATH.parent.mkdir(parents=True, exist_ok=True)

    try:
        run_git(
            "worktree",
            "add",
            "--detach",
            str(WORKTREE_PATH),
            expected_commit,
        )
    except subprocess.CalledProcessError as error:
        return fail(f"git worktree add failed: {error}")

    try:
        actual_commit = subprocess.run(
            ["git", "-C", str(WORKTREE_PATH), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except subprocess.CalledProcessError as error:
        return fail(f"cannot inspect generated worktree: {error}")

    if actual_commit != expected_commit:
        return fail(
            f"commit mismatch: expected {expected_commit}, "
            f"found {actual_commit}"
        )

    print(f"[OK] QEMU worktree created at {WORKTREE_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
