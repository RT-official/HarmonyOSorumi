from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOLCHAIN_ROOT = ROOT / ".toolchain"
STATE_FILE = TOOLCHAIN_ROOT / "toolchain.json"
NPM_CONFIG = """\
registry=https://repo.huaweicloud.com/repository/npm/
@ohos:registry=https://repo.harmonyos.com/npm/
strict-ssl=true
package-lock=false
lockfile=false
"""


def _hvigor_home(local_home: Path) -> Path:
    hvigor_home = local_home / ".hvigor"

    if " " not in str(hvigor_home):
        return hvigor_home
    if os.name == "nt":
        raise RuntimeError("Hvigor requires the project toolchain path to contain no spaces on Windows")

    suffix = hashlib.sha256(str(ROOT).encode("utf-8")).hexdigest()[:12]
    alias = Path(tempfile.gettempdir()) / f"kurumi-browser-{suffix}"

    if alias.is_symlink():
        if alias.resolve() != local_home.resolve():
            raise RuntimeError(f"unexpected Hvigor path alias: {alias}")
    elif alias.exists():
        raise RuntimeError(f"unable to create the Hvigor path alias: {alias}")
    else:
        alias.symlink_to(local_home, target_is_directory=True)

    return alias / ".hvigor"


@dataclass(frozen=True, slots=True)
class Toolchain:
    hvigorw: Path
    node: Path | None = None
    java: Path | None = None
    ohpm: Path | None = None

    def environment(self) -> dict[str, str]:
        environment = os.environ.copy()
        local_home = TOOLCHAIN_ROOT / "home"
        cache_home = local_home / ".cache"
        config_home = local_home / ".config"
        data_home = local_home / ".local" / "share"

        for directory in (local_home, cache_home, config_home, data_home):
            directory.mkdir(parents=True, exist_ok=True)

        npm_config = local_home / ".npmrc"
        if not npm_config.exists():
            npm_config.write_text(NPM_CONFIG, encoding="utf-8")

        hvigor_home = _hvigor_home(local_home)
        hvigor_home.mkdir(parents=True, exist_ok=True)

        environment.update(
            {
                "HOME": str(local_home),
                "HVIGOR_USER_HOME": str(hvigor_home),
                "NPM_CONFIG_USERCONFIG": str(npm_config),
                "XDG_CACHE_HOME": str(cache_home),
                "XDG_CONFIG_HOME": str(config_home),
                "XDG_DATA_HOME": str(data_home),
            }
        )

        if os.name == "nt":
            roaming = local_home / "AppData" / "Roaming"
            local = local_home / "AppData" / "Local"
            roaming.mkdir(parents=True, exist_ok=True)
            local.mkdir(parents=True, exist_ok=True)
            environment.update(
                {
                    "USERPROFILE": str(local_home),
                    "APPDATA": str(roaming),
                    "LOCALAPPDATA": str(local),
                }
            )

        directories = {
            executable.parent
            for executable in (self.hvigorw, self.node, self.java, self.ohpm)
            if executable is not None
        }
        current_path = environment.get("PATH", "")
        local_path = os.pathsep.join(str(directory) for directory in sorted(directories))
        environment["PATH"] = os.pathsep.join(part for part in (local_path, current_path) if part)

        if self.java is not None:
            java_home = self.java.parent.parent
            environment["JAVA_HOME"] = str(java_home)

        return environment

    def hvigor_command(self) -> list[str]:
        suffix = self.hvigorw.suffix.casefold()

        if suffix in {".bat", ".cmd"}:
            command_interpreter = os.environ.get("COMSPEC", "cmd.exe")
            return [command_interpreter, "/d", "/s", "/c", str(self.hvigorw)]

        if suffix == ".js":
            if self.node is None:
                raise RuntimeError("the local Hvigor wrapper requires Node.js")
            return [str(self.node), str(self.hvigorw)]

        return [str(self.hvigorw)]


def _resolved_path(value: str) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def _relative_path(path: Path) -> str:
    return path.resolve().relative_to(ROOT.resolve()).as_posix()


def load_local_toolchain() -> Toolchain | None:
    if not STATE_FILE.is_file():
        return None

    payload = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    paths = payload.get("paths", {})
    hvigor_value = paths.get("hvigorw")

    if not isinstance(hvigor_value, str):
        raise RuntimeError(f"invalid toolchain state in {STATE_FILE}")

    def optional(name: str) -> Path | None:
        value = paths.get(name)
        return _resolved_path(value) if isinstance(value, str) else None

    toolchain = Toolchain(
        hvigorw=_resolved_path(hvigor_value),
        node=optional("node"),
        java=optional("java"),
        ohpm=optional("ohpm"),
    )

    missing = [
        str(executable)
        for executable in (toolchain.hvigorw, toolchain.node, toolchain.java, toolchain.ohpm)
        if executable is not None and not executable.is_file()
    ]
    if missing:
        raise RuntimeError(f"local toolchain is incomplete: {', '.join(missing)}")

    return toolchain


def discover_toolchain(root: Path) -> Toolchain:
    files = [path for path in root.rglob("*") if path.is_file()]

    def find(names: tuple[str, ...], required: bool = False) -> Path | None:
        candidates = [path for path in files if path.name.casefold() in names]
        candidates.sort(key=lambda path: (len(path.parts), str(path).casefold()))

        if candidates:
            return candidates[0].resolve()
        if required:
            raise RuntimeError(f"none of {', '.join(names)} was found in {root}")
        return None

    hvigorw = find(("hvigorw", "hvigorw.bat", "hvigorw.cmd", "hvigorw.js"), required=True)
    assert hvigorw is not None
    return Toolchain(
        hvigorw=hvigorw,
        node=find(("node", "node.exe")),
        java=find(("java", "java.exe")),
        ohpm=find(("ohpm", "ohpm.bat", "ohpm.cmd", "ohpm.exe")),
    )


def save_local_toolchain(toolchain: Toolchain, archive_sha256: str) -> None:
    paths = {"hvigorw": _relative_path(toolchain.hvigorw)}

    for name in ("node", "java", "ohpm"):
        value = getattr(toolchain, name)
        if value is not None:
            paths[name] = _relative_path(value)

    payload = {
        "schema": 1,
        "host": {"platform": sys.platform, "machine": os.uname().machine if hasattr(os, "uname") else "windows"},
        "archive_sha256": archive_sha256,
        "paths": paths,
    }
    TOOLCHAIN_ROOT.mkdir(parents=True, exist_ok=True)
    temporary = STATE_FILE.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(STATE_FILE)
