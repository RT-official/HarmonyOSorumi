from __future__ import annotations

import ctypes
from ctypes import wintypes
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def load_installation(prefix: Path) -> tuple[Path, Path]:
    prefix = prefix.resolve()
    metadata = json.loads((prefix / "current.json").read_text(encoding="utf-8-sig"))
    revision = metadata.get("revision")
    if metadata.get("version") != 1 or not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40,64}", revision):
        raise RuntimeError("Invalid Kurumi installation metadata")
    release = Path(metadata["release"]).resolve()
    if release != (prefix / "versions" / revision).resolve():
        raise RuntimeError("Installed version is outside the expected directory")
    mingw = Path(metadata["mingw_bin"]).resolve()
    for required in (release / "harmony_gui.py", release / ".venv/Scripts/pythonw.exe"):
        if not required.is_file():
            raise RuntimeError(f"Required installation file is missing: {required}")
    if not mingw.is_dir():
        raise RuntimeError("The configured MSYS2 runtime directory is unavailable")
    return release, mingw


@contextmanager
def installation_lock(prefix: Path, *, exclusive: bool = False):
    if os.name != "nt":
        raise RuntimeError("This launcher requires Windows")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    # Shared readers keep the installer's exclusive FileStream lock out.
    handle = kernel.CreateFileW(str(prefix / ".install.lock"), 0x80000000, 0 if exclusive else 1, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise RuntimeError("Kurumi installation is in progress or its lock is unavailable")
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def launch(prefix: Path) -> int:
    prefix = prefix.resolve()
    journal = prefix / '.install-transaction.json'
    if journal.exists():
        with installation_lock(prefix, exclusive=True):
            subprocess.run([sys.executable, str(prefix / 'installation_support.py'), '--recover', '--prefix', str(prefix)],
                           check=True, timeout=60)
    with installation_lock(prefix):
        if journal.exists():
            raise RuntimeError('Installation recovery is required before opening the GUI')
        release, mingw = load_installation(prefix)
        environment = os.environ.copy()
        environment['MSYS2_ROOT'] = str(mingw.parent.parent)
        environment["PATH"] = os.pathsep.join((
            str(release / ".venv/Scripts"), str(mingw), environment.get("PATH", ""),
        ))
        logs = prefix / "data/logs"
        logs.mkdir(parents=True, exist_ok=True)
        destination = logs / f"gui-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}.log"
        with destination.open("ab") as output:
            result = subprocess.run(
                [str(release / ".venv/Scripts/pythonw.exe"), str(release / "harmony_gui.py")],
                cwd=release, env=environment, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, check=False,
            )
        if result.returncode:
            raise RuntimeError(f"Kurumi exited with code {result.returncode}. Log: {destination}")
        return 0


def main() -> int:
    try:
        return launch(Path(__file__).resolve().parent)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        message = str(error)
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(None, message, "HarmonyOS Emulator Kurumi", 0x10)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
