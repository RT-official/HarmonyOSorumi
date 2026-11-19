from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from gui.qemu_devices import QmpClient
from harmony.config import load_device_images
from harmony.hdc import (
    HdcCommandError,
    open_hdc_shell,
    read_sceneboard_state,
    restart_hdc_server,
    start_harmony_ability,
    swipe_harmony_lock_screen,
    wait_for_hdc,
)
from harmony.runtime import process_is_running, terminate_process, wait_for_process_exit
from harmony.sceneboard import SceneBoardFocus


SNAPSHOT_TIMEOUT_SECONDS = 180.0
SNAPSHOT_TAG_PATTERN = re.compile(r"[^a-zA-Z0-9_.-]+")
SNAPSHOT_LINE_PATTERN = re.compile(
    r"^\s*(?P<id>\S+)\s+(?P<tag>\S+)\s+"
    r"(?P<size>\d+(?:\.\d+)?\s+[KMGTPE]iB|\d+\s+B)\s+"
    r"(?P<created>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+"
    r"(?P<clock>\S+)(?:\s+(?P<icount>\S+))?\s*$",
    re.MULTILINE,
)
MISSION_PATTERN = re.compile(r"mission name #\[#([^:\]]+):([^:\]]+):([^\]]+)\]")
BOUNDS_PATTERN = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _tag(name: str) -> str:
    value = SNAPSHOT_TAG_PATTERN.sub("-", name.strip()).strip("-.").lower()
    return value or "harmony-snapshot"


@dataclass(frozen=True, slots=True)
class SnapshotEntry:
    tag: str
    name: str
    created_at: str
    size: str
    clock: str
    state: str
    description: str

    def matches(self, query: str, state: str) -> bool:
        if state != "All snapshots" and self.state != state:
            return False
        value = query.strip().casefold()
        if not value:
            return True
        return value in f"{self.name} {self.tag} {self.description} {self.created_at}".casefold()


class SnapshotProvider:
    def __init__(
        self,
        root: Path,
        instance_id: str,
        qmp_port: int,
        hdc_binary: Path | None = None,
        hdc_port: int | None = None,
        config: Path | None = None,
    ) -> None:
        self.path = root.resolve() / "runtime" / "gui" / "snapshots.json"
        self.instance_id = instance_id
        self.qmp_port = qmp_port
        self.hdc_binary = hdc_binary
        self.hdc_port = hdc_port
        self.config = config

    def snapshots(self, *, timeout: float = SNAPSHOT_TIMEOUT_SECONDS) -> tuple[SnapshotEntry, ...]:
        metadata = self._metadata()
        with QmpClient(self.qmp_port, timeout=timeout) as qmp:
            output = qmp.hmp("info snapshots")
        entries: list[SnapshotEntry] = []
        for match in SNAPSHOT_LINE_PATTERN.finditer(output):
            tag = match.group("tag")
            details = metadata.get(tag, {})
            entries.append(
                SnapshotEntry(
                    tag=tag,
                    name=str(details.get("name", tag)),
                    created_at=str(details.get("created_at", match.group("created"))),
                    size=match.group("size"),
                    clock=match.group("clock"),
                    state="Ready",
                    description=str(details.get("description", "")),
                )
            )
        entries.sort(key=lambda item: item.created_at, reverse=True)
        return tuple(entries)

    def create(self, name: str, description: str = "") -> SnapshotEntry:
        name = name.strip()
        if not name:
            raise ValueError("Snapshot name is required")
        existing = {item.tag for item in self.snapshots()}
        base = _tag(name)
        tag = base
        suffix = 2
        while tag in existing:
            tag = f"{base}-{suffix}"
            suffix += 1
        session = self._capture_session()
        with QmpClient(self.qmp_port, timeout=SNAPSHOT_TIMEOUT_SECONDS) as qmp:
            self._execute(qmp, f"savevm {tag}", "create snapshot")
        metadata = self._metadata()
        metadata[tag] = {
            "name": name,
            "description": description.strip(),
            "created_at": _now(),
            "session": session,
        }
        self._save_metadata(metadata)
        snapshot = next((item for item in self.snapshots() if item.tag == tag), None)
        if snapshot is None:
            raise RuntimeError("QEMU did not publish the created snapshot")
        return snapshot

    def restore(self, snapshot: SnapshotEntry) -> None:
        runtime_pid = self._runtime_pid()
        session = self._metadata().get(snapshot.tag, {}).get("session")
        with QmpClient(self.qmp_port, timeout=SNAPSHOT_TIMEOUT_SECONDS) as qmp:
            self._execute(qmp, f"loadvm {snapshot.tag}", "restore snapshot")
        if not isinstance(session, dict):
            session = self._capture_session(reconnect=True)
            if session:
                metadata = self._metadata()
                metadata.setdefault(snapshot.tag, {})["session"] = session
                self._save_metadata(metadata)
        with QmpClient(self.qmp_port, timeout=SNAPSHOT_TIMEOUT_SECONDS) as qmp:
            qmp.execute("stop")
        self._restart_runtime(runtime_pid)
        self._restore_session(session)

    def delete(self, snapshot: SnapshotEntry) -> None:
        runtime_pid = self._runtime_pid()
        self._stop_runtime(runtime_pid)
        error: Exception | None = None
        try:
            self._delete_disk_snapshots(snapshot.tag)
            metadata = self._metadata()
            metadata.pop(snapshot.tag, None)
            self._save_metadata(metadata)
        except Exception as exception:
            error = exception
        finally:
            self._start_runtime()
        if error is not None:
            raise error

    def _capture_session(self, reconnect: bool = False) -> dict[str, Any]:
        if self.hdc_binary is None or self.hdc_port is None:
            return {}
        try:
            if reconnect:
                restart_hdc_server(self.hdc_binary)
                wait_for_hdc(self.hdc_binary, self.hdc_port, timeout=45)
            result = open_hdc_shell(
                self.hdc_binary,
                self.hdc_port,
                ["hidumper -s AbilityManagerService -a -l"],
            )
            session = self._foreground_session(result.stdout)
            if not session:
                return {}
            layout = open_hdc_shell(
                self.hdc_binary,
                self.hdc_port,
                [
                    "uitest dumpLayout -p /data/local/tmp/harmony-snapshot-layout.json "
                    ">/dev/null 2>&1; cat /data/local/tmp/harmony-snapshot-layout.json"
                ],
            )
            url, coordinates = self._browser_location(layout.stdout, str(session["bundle"]))
            if url:
                session["url"] = url
                session["url_x"], session["url_y"] = coordinates
            return session
        except Exception:
            return {}

    @staticmethod
    def _foreground_session(output: str) -> dict[str, Any]:
        for block in output.split("Mission ID #")[1:]:
            if re.search(r"^\s*state #FOREGROUND\b", block, re.MULTILINE) is None:
                continue
            match = MISSION_PATTERN.search(block)
            if match:
                return {
                    "bundle": match.group(1),
                    "module": match.group(2),
                    "ability": match.group(3),
                }
        return {}

    @staticmethod
    def _browser_location(output: str, bundle: str) -> tuple[str, tuple[int, int]]:
        try:
            root = json.loads(output)
        except json.JSONDecodeError:
            return "", (0, 0)

        def visit(node: Any, active_bundle: str = "") -> tuple[str, tuple[int, int]] | None:
            if not isinstance(node, dict):
                return None
            attributes = node.get("attributes", {})
            if not isinstance(attributes, dict):
                attributes = {}
            current_bundle = str(attributes.get("bundleName") or active_bundle)
            text = str(attributes.get("text", "")).strip()
            if (
                current_bundle == bundle
                and attributes.get("type") == "TextInput"
                and text.startswith(("http://", "https://"))
            ):
                match = BOUNDS_PATTERN.fullmatch(str(attributes.get("bounds", "")))
                if match:
                    left, top, right, bottom = (int(value) for value in match.groups())
                    return text, ((left + right) // 2, (top + bottom) // 2)
            children = node.get("children", ())
            if isinstance(children, list):
                for child in children:
                    found = visit(child, current_bundle)
                    if found is not None:
                        return found
            return None

        return visit(root) or ("", (0, 0))

    def _runtime_pid(self) -> int:
        try:
            content = json.loads((self.path.parents[1] / "state.json").read_text(encoding="utf-8"))
            return int(content["pid"])
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Unable to identify the running QEMU process: {error}") from error

    def _restart_runtime(self, pid: int) -> None:
        self._stop_runtime(pid)
        self._start_runtime()

    def _stop_runtime(self, pid: int) -> None:
        if process_is_running(pid):
            terminate_process(pid)
        if not wait_for_process_exit(pid, timeout=15):
            raise RuntimeError("QEMU did not stop for the snapshot operation")

    def _start_runtime(self) -> None:
        if self.config is None or self.hdc_binary is None or self.hdc_port is None:
            raise RuntimeError("Snapshot restore requires the instance configuration and HDC endpoint")
        command = [
            sys.executable,
            "-m",
            "harmony",
            "start",
            str(self.config),
            "--hdc-port",
            str(self.hdc_port),
        ]
        result = subprocess.run(
            command,
            cwd=self.path.parents[2],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stdout.strip() or "Unable to restart QEMU after snapshot restore")
        self._wait_for_bootstrap()
        restart_hdc_server(self.hdc_binary)
        wait_for_hdc(self.hdc_binary, self.hdc_port, timeout=180)

    def _wait_for_bootstrap(self) -> None:
        deadline = time.monotonic() + 240
        state_path = self.path.parents[1] / "state.json"
        while time.monotonic() < deadline:
            try:
                content = json.loads(state_path.read_text(encoding="utf-8"))
                bootstrap_pid = int(content.get("bootstrap_pid") or 0)
            except (OSError, ValueError, json.JSONDecodeError):
                bootstrap_pid = 0
            if bootstrap_pid <= 0 or not process_is_running(bootstrap_pid):
                return
            time.sleep(1)
        raise RuntimeError("HarmonyOS bootstrap did not finish after snapshot restore")

    def _delete_disk_snapshots(self, tag: str) -> None:
        if self.config is None:
            raise RuntimeError("Snapshot deletion requires the instance configuration")
        images = load_device_images(self.config)
        executable = "qemu-img.exe" if os.name == "nt" else "qemu-img"
        qemu_img = self.path.parents[2] / "workspace" / "qemu-7.1" / "build" / executable
        if not qemu_img.is_file():
            installed = shutil.which(executable)
            if installed is None:
                raise RuntimeError(f"QEMU image utility was not found: {qemu_img}")
            qemu_img = Path(installed)
        disks = (images.system, images.vendor, images.sys_prod, images.userdata, images.cache)
        for disk in disks:
            result = subprocess.run(
                [str(qemu_img), "snapshot", "-l", str(disk)],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=30,
                check=False,
            )
            if result.returncode != 0:
                details = result.stdout.strip() or f"exit code {result.returncode}"
                raise RuntimeError(f"Unable to inspect snapshots from {disk.name}: {details}")
            tags = {line.split()[1] for line in result.stdout.splitlines() if len(line.split()) >= 2 and line.split()[0].isdigit()}
            if tag not in tags:
                raise RuntimeError(f"Snapshot {tag} is missing from {disk.name}")
        for disk in disks:
            result = subprocess.run(
                [str(qemu_img), "snapshot", "-d", tag, str(disk)],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=300,
                check=False,
            )
            if result.returncode != 0:
                details = result.stdout.strip() or f"exit code {result.returncode}"
                raise RuntimeError(f"Unable to delete snapshot {tag} from {disk.name}: {details}")

    def _restore_session(self, session: Any) -> None:
        if not isinstance(session, dict) or self.hdc_binary is None or self.hdc_port is None:
            return
        bundle = str(session.get("bundle", ""))
        module = str(session.get("module", ""))
        ability = str(session.get("ability", ""))
        if not all((bundle, module, ability)):
            return
        self._wait_for_graphics()
        self._unlock_desktop()
        self._start_and_verify_session(bundle, module, ability)
        url = str(session.get("url", ""))
        if not url.startswith(("http://", "https://")):
            return
        x = int(session.get("url_x", 672))
        y = int(session.get("url_y", 188))
        time.sleep(2)
        open_hdc_shell(
            self.hdc_binary,
            self.hdc_port,
            [
                f"uitest uiInput inputText {x} {y} {shlex.quote(url)}; "
                "uitest uiInput keyEvent 2054"
            ],
        )
        self._wait_for_restored_url(bundle, url)

    def _start_and_verify_session(self, bundle: str, module: str, ability: str) -> None:
        deadline = time.monotonic() + 60
        last_composer = ""
        next_attempt = 0.0
        last_error: HdcCommandError | None = None
        while time.monotonic() < deadline:
            now = time.monotonic()
            runtime = open_hdc_shell(
                self.hdc_binary,
                self.hdc_port,
                ["printf '%s' \"$(pidof composer_host)\""],
            ).stdout.strip()
            state = open_hdc_shell(
                self.hdc_binary,
                self.hdc_port,
                ["hidumper -s AbilityManagerService -a -l"],
            ).stdout
            for block in state.split("Mission ID #")[1:]:
                match = MISSION_PATTERN.search(block)
                if (
                    match
                    and match.groups() == (bundle, module, ability)
                    and re.search(r"^\s*state #FOREGROUND\b", block, re.MULTILINE)
                    and re.search(r"^\s*ready #1\b", block, re.MULTILINE)
                ):
                    return
            if runtime and (runtime != last_composer or now >= next_attempt):
                try:
                    start_harmony_ability(self.hdc_binary, self.hdc_port, bundle, module, ability)
                    last_error = None
                except HdcCommandError as error:
                    last_error = error
                last_composer = runtime
                next_attempt = now + 8
            time.sleep(1)
        details = f": {last_error}" if last_error is not None else ""
        raise RuntimeError(f"HarmonyOS did not reopen {bundle}:{module}:{ability}{details}")

    def _wait_for_restored_url(self, bundle: str, expected: str) -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            layout = open_hdc_shell(
                self.hdc_binary,
                self.hdc_port,
                [
                    "uitest dumpLayout -p /data/local/tmp/harmony-snapshot-restore.json "
                    ">/dev/null 2>&1; cat /data/local/tmp/harmony-snapshot-restore.json"
                ],
            )
            current, _coordinates = self._browser_location(layout.stdout, bundle)
            if current == expected:
                return
            time.sleep(1)
        raise RuntimeError(f"HarmonyOS reopened {bundle}, but did not restore {expected}")

    def _wait_for_graphics(self) -> None:
        deadline = time.monotonic() + 120
        stable_composer = ""
        stable_checks = 0
        while time.monotonic() < deadline:
            result = open_hdc_shell(
                self.hdc_binary,
                self.hdc_port,
                [
                    "printf 'wms=%s\\n' \"$(param get bootevent.wms.ready)\"; "
                    "printf 'scene=%s\\n' \"$(pidof com.ohos.sceneboard)\"; "
                    "printf 'composer=%s\\n' \"$(pidof composer_host)\""
                ],
            )
            values = dict(
                line.partition("=")[::2]
                for line in result.stdout.splitlines()
                if "=" in line
            )
            composer = values.get("composer", "").strip()
            ready = values.get("wms", "").strip() == "true" and bool(values.get("scene", "").strip()) and bool(composer)
            if ready and composer == stable_composer:
                stable_checks += 1
            elif ready:
                stable_composer = composer
                stable_checks = 1
            else:
                stable_composer = ""
                stable_checks = 0
            if stable_checks >= 5:
                return
            time.sleep(2)
        raise RuntimeError("HarmonyOS graphics did not become ready after snapshot restore")

    def _unlock_desktop(self) -> None:
        deadline = time.monotonic() + 60
        last_swipe = 0.0
        while time.monotonic() < deadline:
            state = read_sceneboard_state(self.hdc_binary, self.hdc_port)
            if state.focus in (SceneBoardFocus.DESKTOP, SceneBoardFocus.UNLOCKED) and not state.lock_screen_visible:
                return
            now = time.monotonic()
            if (state.lock_screen_visible or state.focus == SceneBoardFocus.LOCK_SCREEN) and now - last_swipe >= 3:
                swipe_harmony_lock_screen(self.hdc_binary, self.hdc_port)
                last_swipe = now
            time.sleep(1)
        raise RuntimeError("HarmonyOS did not unlock after snapshot restore")

    @staticmethod
    def _execute(qmp: QmpClient, command: str, action: str) -> None:
        output = qmp.hmp(command).strip()
        if output:
            raise RuntimeError(f"Unable to {action}: {output}")

    def _metadata(self) -> dict[str, dict[str, Any]]:
        try:
            content = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        instances = content.get("instances", {}) if isinstance(content, dict) else {}
        values = instances.get(self.instance_id, {}) if isinstance(instances, dict) else {}
        if not isinstance(values, dict):
            return {}
        return {str(tag): details for tag, details in values.items() if isinstance(details, dict)}

    def _save_metadata(self, metadata: dict[str, dict[str, Any]]) -> None:
        try:
            content = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            content = {}
        if not isinstance(content, dict):
            content = {}
        instances = content.setdefault("instances", {})
        if not isinstance(instances, dict):
            instances = {}
            content["instances"] = instances
        instances[self.instance_id] = metadata
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(content, output, indent=2)
                output.write("\n")
            temporary.replace(self.path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

