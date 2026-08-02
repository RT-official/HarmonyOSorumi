from __future__ import annotations

import sys

from apply_qemu_overlay import main as apply_qemu_overlay
from clean_qemu_worktree import main as clean_qemu_worktree
from prepare_qemu_worktree import (
    WORKTREE_PATH,
    main as prepare_qemu_worktree,
)


def fail(message: str) -> int:
    print(f"[X] QEMU worktree setup failed: {message}", file=sys.stderr)
    return 1


def main() -> int:
    created_worktree = not WORKTREE_PATH.exists()

    if created_worktree and prepare_qemu_worktree() != 0:
        return 1

    if apply_qemu_overlay() != 0:
        if created_worktree and clean_qemu_worktree() != 0:
            return fail("overlay failed and the new worktree could not be removed")

        return 1

    print(f"[OK] QEMU overlay worktree is ready at {WORKTREE_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
