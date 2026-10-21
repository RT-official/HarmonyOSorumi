from __future__ import annotations

import csv
import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harmony.hdc import install_hdc_package, open_hdc_shell, start_harmony_ability


FIELD_SEPARATOR = "\x1f"
HEADER_MARKER = "__HARMONY_APPLICATION_HEADER__"
RUNTIME_MARKER = "__HARMONY_APPLICATION_RUNTIME__"
MAX_APPLICATIONS = 10_000
BUNDLE_PATTERN = re.compile(r"^[A-Za-z0-9_.]+$")

LIST_COMMAND = r'''
printf '__HARMONY_APPLICATION_HEADER__\n'
index=/data/local/tmp/harmony-applications-$$
bm dump -a > "$index" 2>/dev/null & command=$!
(sleep 3; kill -9 $command 2>/dev/null) & watchdog=$!
wait $command 2>/dev/null
kill $watchdog 2>/dev/null
wait $watchdog 2>/dev/null
while IFS= read -r line; do
    bundle=${line#${line%%[![:space:]]*}}
    case "$bundle" in
        ''|ID:*) continue ;;
    esac
    path=/data/app/el1/bundle/public/$bundle
    pids=$(pidof "$bundle" 2>/dev/null || true)
    set -- $(du -sk "$path" 2>/dev/null)
    size=${1:-0}
    printf '%s\037%s\037%s\n' "$bundle" "$pids" "$size"
done < "$index"
rm -f "$index"
exit 0
'''.strip()


@dataclass(frozen=True, slots=True)
class ApplicationEntry:
    bundle: str
    version: str
    version_code: int
    uid: int
    kind: str
    state: str
    size: int
    enabled: bool
    removable: bool
    vendor: str
    code_path: str
    pids: tuple[int, ...]

    def matches(self, query: str, view: str) -> bool:
        if view == "Running" and self.state != "Running":
            return False
        if view == "Stopped" and self.state != "Stopped":
            return False
        if view == "System" and self.kind != "System":
            return False
        if view == "User" and self.kind != "User":
            return False
        if view == "Disabled" and self.enabled:
            return False
        value = query.strip().casefold()
        if not value:
            return True
        fields = (self.bundle, self.version, str(self.uid), self.kind, self.state, self.vendor, self.code_path)
        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class ApplicationSnapshot:
    applications: tuple[ApplicationEntry, ...]
    running: int
    system: int
    enabled: int


@dataclass(frozen=True, slots=True)
class ApplicationAbility:
    name: str
    module: str
    kind: str
    visible: bool
    enabled: bool
    launcher: bool


@dataclass(frozen=True, slots=True)
class ApplicationModule:
    name: str
    main_ability: str
    hap_path: str
    module_type: int
    abilities: tuple[ApplicationAbility, ...]


@dataclass(frozen=True, slots=True)
class ApplicationDetails:
    application: ApplicationEntry
    app_id: str
    app_identifier: str
    compile_sdk: str
    target_api: int
    compatible_api: int
    distribution: str
    privilege: str
    data_directory: str
    database_directory: str
    install_source: str
    keep_alive: bool
    modules: tuple[ApplicationModule, ...]
    abilities: tuple[ApplicationAbility, ...]
    permissions: tuple[str, ...]
    raw: dict[str, Any]

    @property
    def launch_ability(self) -> ApplicationAbility | None:
        return next((ability for ability in self.abilities if ability.launcher), self.abilities[0] if self.abilities else None)


class ApplicationManagerProvider:
    def __init__(self, binary: Path, port: int) -> None:
        self.binary = binary
        self.port = port

    def load(self) -> ApplicationSnapshot:
        result = open_hdc_shell(self.binary, self.port, [LIST_COMMAND])
        lines = result.stdout.splitlines()
        if not lines or lines.pop(0).strip() != HEADER_MARKER:
            raise RuntimeError("HarmonyOS returned an invalid application header")
        bundles: list[tuple[str, str, int]] = []
        invalid = 0
        for line in lines:
            value = line.strip()
            if not value or value.startswith("ID:"):
                continue
            columns = value.split(FIELD_SEPARATOR)
            if len(columns) != 3 or BUNDLE_PATTERN.fullmatch(columns[0]) is None or not columns[2].isdecimal():
                invalid += 1
                continue
            bundles.append((columns[0], columns[1], int(columns[2]) * 1024))
        applications: list[ApplicationEntry] = []
        for bundle, pids_value, size in bundles:
            if BUNDLE_PATTERN.fullmatch(bundle) is None:
                invalid += 1
                continue
            pids = tuple(int(value) for value in pids_value.split() if value.isdecimal())
            applications.append(
                ApplicationEntry(
                    bundle,
                    "Unknown",
                    0,
                    0,
                    "Unknown",
                    "Running" if pids else "Stopped",
                    size,
                    True,
                    False,
                    "Unknown",
                    f"/data/app/el1/bundle/public/{bundle}",
                    pids,
                )
            )
        if invalid and not applications:
            raise RuntimeError(f"Unable to parse {invalid} application entries")
        if len(applications) > MAX_APPLICATIONS:
            raise RuntimeError(f"Application limit exceeded: {len(applications):,} entries")
        applications.sort(key=lambda item: item.bundle.casefold())
        return ApplicationSnapshot(
            tuple(applications),
            sum(item.state == "Running" for item in applications),
            0,
            sum(item.enabled for item in applications),
        )

    def details(self, application: ApplicationEntry) -> ApplicationDetails:
        bundle = self._bundle(application.bundle)
        quoted = shlex.quote(bundle)
        command = (
            f"printf '{RUNTIME_MARKER}\\037'; "
            f"pidof {quoted} 2>/dev/null || true; "
            f"bm dump -n {quoted} 2>/dev/null & command=$!; "
            "(sleep 3; kill -9 $command 2>/dev/null) & watchdog=$!; "
            "wait $command 2>/dev/null; kill $watchdog 2>/dev/null; "
            "wait $watchdog 2>/dev/null; exit 0"
        )
        result = open_hdc_shell(self.binary, self.port, [command])
        runtime = result.stdout.splitlines()[0].split(FIELD_SEPARATOR, 1)
        pids = tuple(int(value) for value in runtime[1].split() if value.isdecimal()) if len(runtime) == 2 and runtime[0] == RUNTIME_MARKER else ()
        content = result.stdout[result.stdout.find("{") :]
        if not content:
            raise RuntimeError(f"HarmonyOS did not return metadata for {bundle}")
        try:
            root, _ = json.JSONDecoder().raw_decode(content)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"HarmonyOS returned invalid bundle metadata for {bundle}") from error
        application_info = self._mapping(root.get("applicationInfo"))
        modules: list[ApplicationModule] = []
        abilities: list[ApplicationAbility] = []
        for value in self._sequence(root.get("hapModuleInfos")):
            module = self._mapping(value)
            module_name = str(module.get("moduleName") or module.get("name") or "")
            module_abilities: list[ApplicationAbility] = []
            for ability_value in self._sequence(module.get("abilityInfos")):
                ability_info = self._mapping(ability_value)
                ability = ApplicationAbility(
                    str(ability_info.get("name", "")),
                    str(ability_info.get("moduleName") or module_name),
                    self._ability_kind(ability_info),
                    bool(ability_info.get("visible", False)),
                    bool(ability_info.get("enabled", True)),
                    self._launcher(ability_info),
                )
                if ability.name:
                    module_abilities.append(ability)
                    abilities.append(ability)
            modules.append(
                ApplicationModule(
                    module_name,
                    str(module.get("mainAbility") or module.get("mainElementName") or ""),
                    str(module.get("hapPath", "")),
                    int(module.get("moduleType", 0)),
                    tuple(module_abilities),
                )
            )
        updated = ApplicationEntry(
            application.bundle,
            str(root.get("versionName") or application_info.get("versionName") or application.version),
            int(root.get("versionCode") or application_info.get("versionCode") or application.version_code),
            int(root.get("uid") or application_info.get("uid") or application.uid),
            "System" if bool(application_info.get("isSystemApp", application.kind == "System")) else "User",
            "Running" if pids else "Stopped",
            application.size,
            bool(application_info.get("enabled", application.enabled)),
            bool(application_info.get("removable", application.removable)),
            str(root.get("vendor") or application_info.get("vendor") or application.vendor),
            str(application_info.get("codePath") or application.code_path),
            pids,
        )
        return ApplicationDetails(
            updated,
            str(root.get("appId", "")),
            str(root.get("appIdentifier", "")),
            str(application_info.get("compileSdkVersion") or application_info.get("compileSdkType") or ""),
            int(root.get("targetVersion") or application_info.get("apiTargetVersion") or 0),
            int(root.get("compatibleVersion") or application_info.get("apiCompatibleVersion") or 0),
            str(application_info.get("appDistributionType", "")),
            str(application_info.get("appPrivilegeLevel", "")),
            str(application_info.get("dataDir", "")),
            str(application_info.get("dataBaseDir", "")),
            str(application_info.get("installSource", "")),
            bool(root.get("isKeepAlive", application_info.get("keepAlive", False))),
            tuple(modules),
            tuple(abilities),
            tuple(str(item) for item in self._sequence(root.get("reqPermissions"))),
            root,
        )

    def start(self, details: ApplicationDetails, ability: ApplicationAbility | None = None) -> None:
        selected = ability or details.launch_ability
        if selected is None:
            raise RuntimeError(f"{details.application.bundle} does not expose a launchable ability")
        start_harmony_ability(self.binary, self.port, details.application.bundle, selected.module, selected.name)

    def force_stop(self, application: ApplicationEntry) -> None:
        bundle = self._bundle(application.bundle)
        open_hdc_shell(self.binary, self.port, [f"aa force-stop {shlex.quote(bundle)}"])

    def set_enabled(self, application: ApplicationEntry, enabled: bool) -> None:
        bundle = self._bundle(application.bundle)
        operation = "enable" if enabled else "disable"
        open_hdc_shell(self.binary, self.port, [f"bm {operation} -n {shlex.quote(bundle)}"])

    def install(self, package: Path) -> None:
        package = package.expanduser().resolve()
        if not package.is_file() or package.suffix.casefold() not in {".hap", ".hsp"}:
            raise ValueError("Select an existing HAP or HSP package")
        install_hdc_package(self.binary, self.port, package, timeout=600)

    def uninstall(self, application: ApplicationEntry, keep_data: bool = False) -> None:
        if not application.removable:
            raise RuntimeError(f"{application.bundle} is not marked as removable")
        bundle = self._bundle(application.bundle)
        keep = " -k" if keep_data else ""
        open_hdc_shell(self.binary, self.port, [f"bm uninstall -n {shlex.quote(bundle)}{keep}"])

    @staticmethod
    def export_csv(destination: Path, snapshot: ApplicationSnapshot) -> Path:
        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() != ".csv":
            destination = destination.with_suffix(".csv")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(("bundle", "version", "version_code", "uid", "type", "state", "size", "enabled", "removable", "vendor", "code_path", "pids"))
            for application in snapshot.applications:
                writer.writerow(
                    (
                        application.bundle,
                        application.version,
                        application.version_code,
                        application.uid,
                        application.kind,
                        application.state,
                        application.size,
                        application.enabled,
                        application.removable,
                        application.vendor,
                        application.code_path,
                        " ".join(str(pid) for pid in application.pids),
                    )
                )
        return destination

    @staticmethod
    def _bundle(value: str) -> str:
        if BUNDLE_PATTERN.fullmatch(value) is None:
            raise ValueError("Invalid HarmonyOS bundle identifier")
        return value

    @staticmethod
    def _mapping(value: Any) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _sequence(value: Any) -> list[Any]:
        return value if isinstance(value, list) else []

    @staticmethod
    def _ability_kind(value: dict[str, Any]) -> str:
        return "Extension" if int(value.get("extensionAbilityType", 255)) != 255 else "Ability"

    @staticmethod
    def _launcher(value: dict[str, Any]) -> bool:
        if bool(value.get("isLauncherAbility", False)):
            return True
        for skill in ApplicationManagerProvider._sequence(value.get("skills")):
            actions = ApplicationManagerProvider._sequence(ApplicationManagerProvider._mapping(skill).get("actions"))
            if "action.system.home" in actions:
                return True
        return False
