from __future__ import annotations

import csv
import re
import shlex
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath

from harmony.hdc import open_hdc_shell, receive_hdc_file


# Os separadores ASCII preservam espaços e tabs comuns sem depender do formato
# textual do ls. Entradas que utilizam estes controles são rejeitadas pelo
# parser em vez de serem apresentadas com metadados associados incorretamente.
FIELD_SEPARATOR = "\x1f"
RECORD_SEPARATOR = "\x1e"
ROOT_MARKER = "__HARMONY_FS_ROOT__"

MAX_ENTRIES = 10_000
REMOTE_PATH_PATTERN = re.compile(r"^/[^\x00-\x1f\x7f]*$")

# O diretório é resolvido pelo próprio guest antes da coleta. Com isso, a GUI
# recebe o caminho real mesmo quando o usuário atravessa links simbólicos.
LIST_COMMAND = r'''
requested={path}
cd "$requested" 2>/dev/null || exit 44
root=$(pwd -P) || exit 45
printf '__HARMONY_FS_ROOT__\037%s\036' "$root"
count=0
for entry in "$root"/* "$root"/.[!.]* "$root"/..?*; do
    test -e "$entry" || test -L "$entry" || continue
    if test -L "$entry"; then
        kind=l
        target=$(readlink "$entry" 2>/dev/null || true)
    elif test -d "$entry"; then
        kind=d
        target=
    else
        kind=f
        target=
    fi
    name=${{entry##*/}}
    mode=$(stat -c %a "$entry" 2>/dev/null || printf '?')
    owner=$(stat -c %u:%g "$entry" 2>/dev/null || printf '?')
    size=$(stat -c %s "$entry" 2>/dev/null || printf '0')
    modified=$(stat -c %Y "$entry" 2>/dev/null || printf '0')
    printf '%s\037%s\037%s\037%s\037%s\037%s\037%s\036' \
        "$kind" "$name" "$mode" "$owner" "$size" "$modified" "$target"
    count=$((count + 1))
    test "$count" -gt 10000 && break
done
'''.strip()


def normalize_remote_path(value: str,) -> str:

    path = value.strip() or "/"

    if REMOTE_PATH_PATTERN.fullmatch(path) is None:

        raise ValueError("Guest path must be an absolute POSIX path")

    normalized = str(PurePosixPath(path))

    return normalized if normalized.startswith("/") else f"/{normalized}"


@dataclass(frozen=True, slots=True)
class FileSystemEntry:
    """Representa uma entrada retornada pelo sistema de arquivos do guest."""

    path: str
    name: str
    kind: str
    permissions: str
    owner: str
    size: int
    modified: int
    link_target: str = ""

    @property
    def type_name(self,) -> str:

        names = {

            "d": "Directory",
            "f": "File",
            "l": "Link",

        }

        return names.get(self.kind, "Unknown")

    @property
    def modified_at(self,) -> str:

        try:

            return datetime.fromtimestamp(self.modified).astimezone().strftime("%Y-%m-%d %H:%M:%S")

        except (OSError, OverflowError, ValueError):

            return str(self.modified)

    @property
    def directory(self,) -> bool:

        return self.kind == "d"

    def matches(self, query: str, view: str,) -> bool:

        if view == "Files" and self.kind != "f":

            return False

        if view == "Directories" and self.kind != "d":

            return False

        if view == "Links" and self.kind != "l":

            return False

        value = query.strip().casefold()

        return (

            not value
            or value in self.name.casefold()
            or value in self.link_target.casefold()

        )


@dataclass(frozen=True, slots=True)
class FileSystemSnapshot:
    """Mantém uma leitura consistente de um diretório remoto."""

    path: str
    entries: tuple[FileSystemEntry, ...]


class FileSystemProvider:
    """Navega e recebe arquivos do guest sem alterar seu conteúdo."""

    def __init__(self, binary: Path, port: int,) -> None:

        self.binary = binary
        self.port = port

    def list_directory(self, path: str,) -> FileSystemSnapshot:

        requested = normalize_remote_path(path)
        command = LIST_COMMAND.format(path=shlex.quote(requested))
        result = open_hdc_shell(self.binary, self.port, [command])
        records = [

            record
            for record in result.stdout.split(RECORD_SEPARATOR)
            if record

        ]

        if not records:

            raise RuntimeError(f"HarmonyOS did not return directory metadata for {requested}")

        marker = records.pop(0).split(FIELD_SEPARATOR, 1)

        if len(marker) != 2 or marker[0] != ROOT_MARKER:

            raise RuntimeError("HarmonyOS returned an invalid directory header")

        root = normalize_remote_path(marker[1])
        entries: list[FileSystemEntry] = []
        invalid = 0

        for record in records:

            columns = record.split(FIELD_SEPARATOR)

            if len(columns) != 7:

                invalid += 1

                continue

            kind, name, permissions, owner, size, modified, target = columns

            if (

                kind not in { "d", "f", "l" }
                or not name
                or "/" in name
                or not size.isdecimal()
                or not modified.isdecimal()

            ):

                invalid += 1

                continue

            entries.append(

                FileSystemEntry(

                    str(PurePosixPath(root) / name),
                    name,
                    kind,
                    permissions,
                    owner,
                    int(size),
                    int(modified),
                    target,

                )

            )

        if invalid:

            raise RuntimeError(f"Unable to parse {invalid} file system entries in {root}")

        if len(entries) > MAX_ENTRIES:

            raise RuntimeError(f"Directory entry limit reached in {root}: {MAX_ENTRIES:,}")

        entries.sort(

            key=lambda entry: (

                entry.kind != "d",
                entry.kind != "l",
                entry.name.casefold(),

            )

        )

        return FileSystemSnapshot(root, tuple(entries))

    def receive(self, entry: FileSystemEntry, destination: Path,) -> Path:

        if entry.directory:

            raise ValueError("Directories cannot be downloaded as a single file")

        destination = destination.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)

        receive_hdc_file(

            self.binary,
            self.port,
            entry.path,
            destination,

        )

        if not destination.is_file():

            raise RuntimeError("The selected guest file was not received")

        if entry.kind == "f" and destination.stat().st_size != entry.size:

            destination.unlink(missing_ok=True)

            raise RuntimeError(f"Incomplete guest file: expected {entry.size} bytes")

        return destination

    @staticmethod
    def export_csv(destination: Path, snapshot: FileSystemSnapshot,) -> Path:

        destination = destination.expanduser().resolve()

        if destination.suffix.casefold() != ".csv":

            destination = destination.with_suffix(".csv")

        destination.parent.mkdir(parents=True, exist_ok=True)

        with destination.open("w", newline="", encoding="utf-8") as output:

            writer = csv.writer(output)
            writer.writerow(

                (

                    "path",
                    "name",
                    "type",
                    "permissions",
                    "owner",
                    "size",
                    "modified",
                    "link_target",

                )

            )

            for entry in snapshot.entries:

                writer.writerow(

                    (

                        entry.path,
                        entry.name,
                        entry.type_name,
                        entry.permissions,
                        entry.owner,
                        entry.size,
                        entry.modified_at,
                        entry.link_target,

                    )

                )

        return destination

    @staticmethod
    def parent(path: str,) -> str:

        normalized = PurePosixPath(normalize_remote_path(path))

        return str(normalized.parent) if str(normalized) != "/" else "/"
