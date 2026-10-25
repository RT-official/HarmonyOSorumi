from __future__ import annotations

import base64
import json
import re
import shlex
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from harmony.hdc import open_hdc_shell, receive_hdc_file, send_hdc_file


REMOTE_DATABASE = "/data/app/el1/0/database/com.ohos.settingsdata/entry/rdb/settingsdata.db"
PROXY_KEYS = (
    "settings.netmanager.proxy_host",
    "settings.netmanager.proxy_port",
    "settings.netmanager.proxy_exclusions",
)
TABLES = ("SETTINGSDATA", "USER_SETTINGSDATA_100")
MISSION_PATTERN = re.compile(r"mission name #\[#([^:\]]+):([^:\]]+):([^\]]+)\]")


@dataclass(frozen=True, slots=True)
class ForegroundAbility:
    bundle: str
    module: str
    ability: str


@dataclass(slots=True)
class GuestProxyState:
    backup: Path
    guest_backup: str
    values: dict[str, dict[str, str | None]]


class GuestProxyRouter:
    def __init__(self, root: Path, binary: Path, port: int) -> None:
        self.root = root
        self.binary = binary
        self.port = port
        self.state_path = root / "runtime" / "proxy" / "guest-state.json"

    @property
    def active(self) -> bool:
        return self.state_path.is_file()

    def apply(self, host: str, port: int) -> None:
        if self.state_path.is_file():
            raise RuntimeError("A guest proxy backup is already active; stop the current proxy first")

        foreground = self._foreground_ability()
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
        backup = self.root / "runtime" / "proxy" / "backups" / stamp
        guest_backup = f"/data/local/tmp/harmony-proxy-backup-{stamp}"
        backup.mkdir(parents=True, exist_ok=False)

        # O DistributedData mantém o banco aberto, enquanto o NetConnManager
        # mantém o proxy em memória. Ambos precisam parar antes da substituição.
        self._stop_services()
        try:
            self._backup(backup, guest_backup)
            database = backup / "modified-settingsdata.db"
            shutil.copy2(backup / "settingsdata.db", database)
            values = self._write_proxy(database, host, port)
            self._replace(database)
            self._write_state(GuestProxyState(backup, guest_backup, values))
        except Exception:
            self._restore_emergency(guest_backup)
            raise
        finally:
            self._start_services()

        self._publish_proxy_change()
        self._restart_foreground_ability(foreground)

    def restore(self) -> None:
        if not self.state_path.is_file():
            return
        foreground = self._foreground_ability()
        state = self._read_state()
        current = state.backup / "current-settingsdata.db"

        self._stop_services()
        try:
            self._receive_database(current)
            self._restore_values(current, state.values)
            self._replace(current)
            self._remove_guest_backup(state.guest_backup)
            self.state_path.unlink(missing_ok=True)
        except Exception:
            self._restore_emergency(state.guest_backup)
            raise
        finally:
            self._start_services()

        self._publish_proxy_change()
        self._restart_foreground_ability(foreground)

    def open_certificate_installer(self, certificate: Path) -> str:
        if not certificate.is_file():
            raise RuntimeError("Start the HTTP proxy once to generate its CA certificate")

        temporary = "/data/local/tmp/harmony-proxy-ca.pem"
        downloads = "/storage/cloud/100/files/Docs/Download/HarmonyProxyCA.pem"
        send_hdc_file(self.binary, self.port, certificate, temporary)
        command = (
            f"cp {temporary} {downloads} && chmod 640 {downloads} && "
            "aa start -a MainAbility -b com.ohos.certmanager -m phone "
            f"-A ohos.want.action.viewData -U file://{downloads} "
            "-t application/pem-certificate-chain"
        )
        open_hdc_shell(self.binary, self.port, [command])
        return downloads

    def _backup(self, destination: Path, guest_backup: str) -> None:
        command = (
            f"mkdir -p {guest_backup} && "
            f"cp -p {REMOTE_DATABASE} {guest_backup}/settingsdata.db && "
            f"if [ -f {REMOTE_DATABASE}-wal ]; then cp -p {REMOTE_DATABASE}-wal {guest_backup}/settingsdata.db-wal; fi && "
            f"if [ -f {REMOTE_DATABASE}-shm ]; then cp -p {REMOTE_DATABASE}-shm {guest_backup}/settingsdata.db-shm; fi"
        )
        open_hdc_shell(self.binary, self.port, [command])
        self._receive_database(destination / "settingsdata.db")

    def _receive_database(self, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        receive_hdc_file(self.binary, self.port, REMOTE_DATABASE, destination)
        for suffix in ("-wal", "-shm"):
            companion = destination.with_name(destination.name + suffix)
            companion.unlink(missing_ok=True)
            if self._remote_exists(f"{REMOTE_DATABASE}{suffix}"):
                receive_hdc_file(self.binary, self.port, f"{REMOTE_DATABASE}{suffix}", companion)

    @staticmethod
    def _write_proxy(database: Path, host: str, port: int) -> dict[str, dict[str, str | None]]:
        values: dict[str, dict[str, str | None]] = {}
        connection = sqlite3.connect(database)
        try:
            connection.execute("PRAGMA wal_checkpoint(FULL)")
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("BEGIN IMMEDIATE")
            replacements = {
                PROXY_KEYS[0]: base64.b64encode(host.encode("utf-8")).decode("ascii"),
                PROXY_KEYS[1]: str(port),
                PROXY_KEYS[2]: "NONE",
            }
            for table in TABLES:
                values[table] = {}
                for key, value in replacements.items():
                    row = connection.execute(f"SELECT VALUE FROM {table} WHERE KEYWORD = ?", (key,)).fetchone()
                    values[table][key] = None if row is None else str(row[0])
                    connection.execute(
                        f"INSERT INTO {table} (KEYWORD, VALUE) VALUES (?, ?) "
                        "ON CONFLICT(KEYWORD) DO UPDATE SET VALUE = excluded.VALUE",
                        (key, value),
                    )
            connection.commit()
        finally:
            connection.close()
        return values

    @staticmethod
    def _restore_values(database: Path, values: dict[str, dict[str, str | None]]) -> None:
        connection = sqlite3.connect(database)
        try:
            connection.execute("PRAGMA wal_checkpoint(FULL)")
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("BEGIN IMMEDIATE")
            for table, entries in values.items():
                for key, value in entries.items():
                    if value is None:
                        connection.execute(f"DELETE FROM {table} WHERE KEYWORD = ?", (key,))
                    else:
                        connection.execute(f"UPDATE {table} SET VALUE = ? WHERE KEYWORD = ?", (value, key))
            connection.commit()
        finally:
            connection.close()

    def _replace(self, database: Path) -> None:
        remote = "/data/local/tmp/harmony-proxy-settingsdata.db"
        send_hdc_file(self.binary, self.port, database, remote)
        command = (
            f"cp {remote} {REMOTE_DATABASE}.new && "
            f"chown 20001:ddms {REMOTE_DATABASE}.new && chmod 660 {REMOTE_DATABASE}.new && "
            f"mv {REMOTE_DATABASE}.new {REMOTE_DATABASE} && "
            f"rm -f {REMOTE_DATABASE}-wal {REMOTE_DATABASE}-shm {remote}"
        )
        open_hdc_shell(self.binary, self.port, [command])

    def _restore_emergency(self, guest_backup: str) -> None:
        if not guest_backup or not self._remote_exists(f"{guest_backup}/settingsdata.db"):
            return
        command = (
            f"cp -p {guest_backup}/settingsdata.db {REMOTE_DATABASE} && "
            f"rm -f {REMOTE_DATABASE}-wal {REMOTE_DATABASE}-shm && "
            f"if [ -f {guest_backup}/settingsdata.db-wal ]; then cp -p {guest_backup}/settingsdata.db-wal {REMOTE_DATABASE}-wal; fi && "
            f"if [ -f {guest_backup}/settingsdata.db-shm ]; then cp -p {guest_backup}/settingsdata.db-shm {REMOTE_DATABASE}-shm; fi"
        )
        open_hdc_shell(self.binary, self.port, [command])

    def _remove_guest_backup(self, guest_backup: str) -> None:
        open_hdc_shell(self.binary, self.port, [f"rm -rf {guest_backup}"])

    def _remote_exists(self, path: str) -> bool:
        result = open_hdc_shell(self.binary, self.port, [f"if [ -e {path} ]; then echo yes; fi"])
        return result.stdout.strip() == "yes"

    def _stop_services(self) -> None:
        command = "begetctl stop_service netmanager && begetctl stop_service distributeddata"
        open_hdc_shell(self.binary, self.port, [command])

    def _start_services(self) -> None:
        command = (
            "begetctl start_service distributeddata && sleep 2 && "
            "begetctl start_service netmanager"
        )
        open_hdc_shell(self.binary, self.port, [command])

    def _publish_proxy_change(self) -> None:
        command = (
            "for attempt in 1 2 3 4 5; do "
            "if pidof netmanager >/dev/null; then sleep 1; break; fi; "
            "sleep 1; "
            "done && "
            "cem publish -e usual.event.HTTP_PROXY_CHANGE -d 'Global HttpProxy Changed'"
        )
        result = open_hdc_shell(self.binary, self.port, [command])
        if "successfully" not in result.stdout:
            raise RuntimeError("HarmonyOS did not publish the global HTTP proxy change event")

    def _foreground_ability(self) -> ForegroundAbility | None:
        result = open_hdc_shell(
            self.binary,
            self.port,
            ["hidumper -s AbilityManagerService -a -l"],
        )
        for block in result.stdout.split("Mission ID #")[1:]:
            if re.search(r"^\s*state #FOREGROUND\b", block, re.MULTILINE) is None:
                continue
            if re.search(r"^\s*launcher #1\b", block, re.MULTILINE) is not None:
                return None
            match = MISSION_PATTERN.search(block)
            if match is not None:
                return ForegroundAbility(*match.groups())
        return None

    def _restart_foreground_ability(self, foreground: ForegroundAbility | None) -> None:
        if foreground is None:
            return
        bundle = shlex.quote(foreground.bundle)
        module = shlex.quote(foreground.module)
        ability = shlex.quote(foreground.ability)
        command = (
            f"aa force-stop {bundle} && sleep 1 && "
            f"aa start -a {ability} -b {bundle} -m {module}"
        )
        open_hdc_shell(self.binary, self.port, [command])

    def _write_state(self, state: GuestProxyState) -> None:
        content = {
            "backup": str(state.backup),
            "guest_backup": state.guest_backup,
            "values": state.values,
        }
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.state_path)

    def _read_state(self) -> GuestProxyState:
        content = json.loads(self.state_path.read_text(encoding="utf-8"))
        return GuestProxyState(Path(content["backup"]), str(content["guest_backup"]), dict(content["values"]))
