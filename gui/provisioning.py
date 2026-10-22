from __future__ import annotations

import json
import os
import re
import shlex
import tempfile
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from harmony.arkweb import ensure_arkweb_core
from harmony.hdc import configure_harmony_network, open_hdc_shell
from harmony.paths import ProjectPaths
from harmony.wallpaper import (
    guest_file_sha256,
    install_wallpaper,
    prepare_wallpaper,
    reload_sceneboard,
    reload_wallpaper_service,
)


PROFILE_ID_PATTERN = re.compile(r"[^a-zA-Z0-9_-]+")
LOCALE_PATTERN = re.compile(r"^[a-z]{2,3}(?:-[A-Z][a-z]{3})?-[A-Z]{2}$")
TIMEZONE_PATTERN = re.compile(r"^[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)+$")
TELEPORT_RESOLUTION = "1344x2772"
WALLPAPER_DESTINATIONS = ("/etc/wallpaperdefault.jpeg", "/etc/wallpaperlockdefault.jpeg")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _identifier(value: str) -> str:
    return PROFILE_ID_PATTERN.sub("-", value.strip()).strip("-").lower() or "harmony-profile"


@dataclass(slots=True)
class ProvisioningProfile:
    id: str
    name: str
    language: str = "en-Latn-US"
    locale: str = "en-Latn-CN"
    timezone: str = "America/Sao_Paulo"
    resolution: str = TELEPORT_RESOLUTION
    restore_network: bool = True
    ensure_arkweb: bool = True
    wallpaper_home: str = ""
    wallpaper_lock: str = ""
    created_at: str = ""
    updated_at: str = ""
    last_applied: str = ""

    @property
    def wallpaper(self) -> str:
        if self.wallpaper_home and self.wallpaper_lock:
            return "Custom pair"
        return "Keep current"

    @property
    def state(self) -> str:
        try:
            self.validate()
        except ValueError:
            return "Invalid"
        return "Ready"

    def validate(self) -> None:
        if not self.name.strip():
            raise ValueError("Profile name is required")
        if LOCALE_PATTERN.fullmatch(self.language) is None:
            raise ValueError(f"Invalid HarmonyOS language: {self.language}")
        if LOCALE_PATTERN.fullmatch(self.locale) is None:
            raise ValueError(f"Invalid HarmonyOS locale: {self.locale}")
        if TIMEZONE_PATTERN.fullmatch(self.timezone) is None:
            raise ValueError(f"Invalid timezone: {self.timezone}")
        if self.resolution != TELEPORT_RESOLUTION:
            raise ValueError(f"Teleport uses the fixed {TELEPORT_RESOLUTION} guest resolution")
        if bool(self.wallpaper_home) != bool(self.wallpaper_lock):
            raise ValueError("Home and lock screen wallpapers must be selected together")
        for value in (self.wallpaper_home, self.wallpaper_lock):
            if value and not Path(value).expanduser().is_file():
                raise ValueError(f"Wallpaper file was not found: {value}")


@dataclass(frozen=True, slots=True)
class ProvisioningResult:
    steps: tuple[str, ...]
    restart_required: bool


class ProvisioningStore:
    def __init__(self, root: Path) -> None:
        self.path = root.resolve() / "runtime" / "gui" / "provisioning.json"

    def profiles(self) -> list[ProvisioningProfile]:
        try:
            content = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(content, list):
            return []
        allowed = {item.name for item in fields(ProvisioningProfile)}
        profiles: list[ProvisioningProfile] = []
        for value in content:
            if not isinstance(value, dict):
                continue
            try:
                profiles.append(ProvisioningProfile(**{key: item for key, item in value.items() if key in allowed}))
            except TypeError:
                continue
        return profiles

    def save(self, profiles: list[ProvisioningProfile]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump([asdict(profile) for profile in profiles], output, indent=2)
                output.write("\n")
            temporary.replace(self.path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def upsert(self, profile: ProvisioningProfile) -> ProvisioningProfile:
        profile.validate()
        profiles = self.profiles()
        now = _now()
        profile.updated_at = now
        if not profile.created_at:
            profile.created_at = now
        for index, current in enumerate(profiles):
            if current.id == profile.id:
                profiles[index] = profile
                break
        else:
            profile.id = self._unique_identifier(profile.name, profiles)
            profiles.append(profile)
        self.save(profiles)
        return profile

    def delete(self, identifier: str) -> None:
        self.save([profile for profile in self.profiles() if profile.id != identifier])

    @staticmethod
    def _unique_identifier(name: str, profiles: list[ProvisioningProfile]) -> str:
        base = _identifier(name)
        identifiers = {profile.id for profile in profiles}
        identifier = base
        suffix = 2
        while identifier in identifiers:
            identifier = f"{base}-{suffix}"
            suffix += 1
        return identifier


class ProvisioningProvider:
    def __init__(self, root: Path, binary: Path, port: int) -> None:
        self.paths = ProjectPaths(root.resolve())
        self.binary = binary
        self.port = port

    def apply(self, profile: ProvisioningProfile, progress: Callable[[str], None] | None = None) -> ProvisioningResult:
        profile.validate()
        steps: list[str] = []

        def completed(message: str) -> None:
            steps.append(message)
            if progress is not None:
                progress(message)

        language_before = self._parameter("persist.global.language")
        locale_before = self._parameter("persist.global.locale")
        timezone_before = self._parameter("persist.time.timezone")
        locale_changed = (language_before, locale_before, timezone_before) != (
            profile.language,
            profile.locale,
            profile.timezone,
        )
        command = (
            f"param set persist.global.language {shlex.quote(profile.language)} && "
            f"param set persist.global.locale {shlex.quote(profile.locale)} && "
            f"param set persist.global.preferredLanguages {shlex.quote(profile.language)} && "
            f"param set persist.time.timezone {shlex.quote(profile.timezone)} && param save"
        )
        open_hdc_shell(self.binary, self.port, [command])
        completed(f"Language and locale configured as {profile.language} / {profile.locale} ({profile.timezone})")

        if profile.restore_network:
            configure_harmony_network(self.binary, self.port)
            completed("Default guest network route restored")

        if profile.ensure_arkweb:
            installed = ensure_arkweb_core(self.paths, self.binary, self.port)
            completed("ArkWebCore installed" if installed else "ArkWebCore already available")

        if profile.wallpaper_home and profile.wallpaper_lock:
            self._install_wallpapers(profile)
            completed("Home and lock screen wallpapers installed")

        return ProvisioningResult(tuple(steps), locale_changed)

    def _parameter(self, name: str) -> str:
        result = open_hdc_shell(self.binary, self.port, [f"param get {name}"])
        return result.stdout.strip()

    def _install_wallpapers(self, profile: ProvisioningProfile) -> None:
        changed = False
        sources = (Path(profile.wallpaper_home).expanduser(), Path(profile.wallpaper_lock).expanduser())
        for source, destination in zip(sources, WALLPAPER_DESTINATIONS):
            prepared, digest = prepare_wallpaper(self.paths, source)
            if guest_file_sha256(self.binary, self.port, destination) == digest:
                continue
            install_wallpaper(self.binary, self.port, prepared, destination, 180)
            if guest_file_sha256(self.binary, self.port, destination) != digest:
                raise RuntimeError(f"Wallpaper verification failed: {destination}")
            changed = True
        if changed:
            reload_wallpaper_service(self.binary, self.port)
            reload_sceneboard(self.binary, self.port)
