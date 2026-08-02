from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "qemu-overlay" / "manifest.json"
QEMU_PATH = ROOT / "third_party" / "qemu"


def fail(message: str) -> int:
    print(f"[X] QEMU validation failed: {message}", file=sys.stderr)
    return 1


def run_git(*arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(QEMU_PATH), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def main() -> int:
    try:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return fail(f"cannot read {MANIFEST_PATH}: {error}")

    if manifest.get("version") != 1:
        return fail("unsupported overlay manifest version")

    qemu = manifest.get("qemu")
    if not isinstance(qemu, dict):
        return fail("missing QEMU configuration")

    expected_repository = qemu.get("repository")
    expected_commit = qemu.get("commit")

    if not isinstance(expected_repository, str) or not expected_repository:
        return fail("missing QEMU repository")

    if not isinstance(expected_commit, str) or len(expected_commit) != 40:
        return fail("invalid QEMU commit")

    if not QEMU_PATH.is_dir():
        return fail("QEMU submodule is not initialized")

    try:
        actual_repository = run_git("remote", "get-url", "origin")
        actual_commit = run_git("rev-parse", "HEAD")
        worktree_status = run_git("status", "--porcelain")
    except subprocess.CalledProcessError as error:
        return fail(f"cannot inspect QEMU submodule: {error}")

    if actual_repository != expected_repository:
        return fail(
            f"repository mismatch: expected {expected_repository}, "
            f"found {actual_repository}"
        )

    if actual_commit != expected_commit:
        return fail(
            f"commit mismatch: expected {expected_commit}, "
            f"found {actual_commit}"
        )

    if worktree_status:
        return fail("QEMU submodule contains local modifications")

    print(f"[OK] QEMU source validated at {actual_commit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
