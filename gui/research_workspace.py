from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4


WORKSPACE_VERSION = 1

ARTIFACT_TYPES = (

    "Logs",
    "Dumps",
    "Captures",
    "Screenshots",
    "Notes",

)

TYPE_EXTENSIONS = {

    "Logs": { ".hilog", ".log", ".trace" },
    "Dumps": { ".bin", ".core", ".dmp", ".dump", ".raw" },
    "Captures": { ".csv", ".json", ".pcap", ".pcapng" },
    "Screenshots": { ".bmp", ".jpeg", ".jpg", ".png", ".webp" },
    "Notes": { ".md", ".txt" },

}

SLUG_PATTERN = re.compile(r"[^a-zA-Z0-9_-]+")

T = TypeVar("T")


def _now() -> str:

    return datetime.now().astimezone().isoformat(timespec="seconds")


def _slug(value: str,) -> str:

    return SLUG_PATTERN.sub("-", value.strip()).strip("-").lower() or "research"


def _identifier(value: str,) -> str:

    return f"{_slug(value)}-{uuid4().hex[:8]}"


def _sha256(path: Path,) -> str:
    """Calcula o hash em blocos para não manter dumps inteiros na memória."""

    digest = hashlib.sha256()

    with path.open("rb") as source:

        for block in iter(lambda: source.read(1024 * 1024), b""):

            digest.update(block)

    return digest.hexdigest()


def _record(value: object, record_type: type[T],) -> T | None:

    if not isinstance(value, dict):

        return None

    allowed = {item.name for item in fields(record_type)}

    try:

        return record_type(

            **{

                key: item
                for key, item in value.items()
                if key in allowed

            }

        )

    except TypeError:

        return None


@dataclass(slots=True)
class ResearchSession:
    """Identifica um caso de pesquisa e a instância relacionada a ele."""

    id: str
    name: str
    description: str = ""
    tags: str = ""
    instance_id: str = ""
    created_at: str = ""
    updated_at: str = ""

    def matches(self, query: str,) -> bool:

        value = query.strip().casefold()

        if not value:

            return True

        fields = (

            self.name,
            self.description,
            self.tags,
            self.instance_id,

        )

        return any(value in field.casefold() for field in fields)


@dataclass(slots=True)
class ResearchArtifact:
    """Descreve uma cópia preservada dentro de uma sessão de pesquisa."""

    id: str
    session_id: str
    name: str
    kind: str
    source: str
    path: str
    size: int
    sha256: str
    tags: str = ""
    created_at: str = ""

    def matches(self, query: str, kind: str,) -> bool:

        if kind != "All artifacts" and self.kind != kind:

            return False

        value = query.strip().casefold()

        if not value:

            return True

        fields = (

            self.name,
            self.kind,
            self.source,
            self.tags,
            self.sha256,

        )

        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class ResearchWorkspaceSnapshot:
    """Expõe uma leitura consistente do índice para a interface."""

    sessions: tuple[ResearchSession, ...]
    artifacts: tuple[ResearchArtifact, ...]


class ResearchWorkspace:
    """Organiza sessões e artefatos abaixo do diretório local de runtime."""

    def __init__(self, root: Path,) -> None:

        self.root = root.resolve() / "runtime" / "research-workspace"
        self.index = self.root / "workspace.json"
        self._lock = threading.RLock()

    def snapshot(self,) -> ResearchWorkspaceSnapshot:

        with self._lock:

            content = self._read()
            sessions = tuple(

                session
                for value in content["sessions"]
                if (session := _record(value, ResearchSession)) is not None

            )
            identifiers = {session.id for session in sessions}
            artifacts = tuple(

                artifact
                for value in content["artifacts"]
                if (artifact := _record(value, ResearchArtifact)) is not None
                and artifact.session_id in identifiers

            )

        return ResearchWorkspaceSnapshot(sessions, artifacts)

    def create_session(self, name: str, description: str = "", tags: str = "", instance_id: str = "",) -> ResearchSession:

        if not name.strip():

            raise ValueError("Session name is required")

        now = _now()
        session = ResearchSession(

            _identifier(name),
            name.strip(),
            description.strip(),
            tags.strip(),
            instance_id,
            now,
            now,

        )
        directory = self.session_directory(session)

        with self._lock:

            content = self._read()
            directory.mkdir(parents=True, exist_ok=False)

            try:

                content["sessions"].append(asdict(session))
                self._write(content)

            except Exception:

                shutil.rmtree(directory, ignore_errors=True)

                raise

        return session

    def delete_session(self, session: ResearchSession,) -> None:

        with self._lock:

            content = self._read()
            sessions = self._dictionaries(content["sessions"])
            artifacts = self._dictionaries(content["artifacts"])

            if not any(value.get("id") == session.id for value in sessions):

                raise ValueError("Research session was not found")

            directory = self.session_directory(session)
            temporary = self.root / f".removed-{session.id}-{uuid4().hex}"

            if directory.exists():

                directory.replace(temporary)

            try:

                content["sessions"] = [value for value in sessions if value.get("id") != session.id]
                content["artifacts"] = [value for value in artifacts if value.get("session_id") != session.id]
                self._write(content)

            except Exception:

                if temporary.exists():

                    temporary.replace(directory)

                raise

            shutil.rmtree(temporary, ignore_errors=True)

    def import_artifact(self, session: ResearchSession, source: Path, kind: str = "", tags: str = "",) -> ResearchArtifact:

        source = source.expanduser().resolve()

        if not source.is_file():

            raise FileNotFoundError(f"Artifact was not found: {source}")

        selected_kind = kind if kind in ARTIFACT_TYPES else self.infer_type(source)
        directory = self.session_directory(session)
        directory.mkdir(parents=True, exist_ok=True)
        destination = self._available_path(directory, source.name)
        temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.part")

        try:

            shutil.copy2(source, temporary)
            temporary.replace(destination)

        except Exception:

            temporary.unlink(missing_ok=True)

            raise

        artifact = self._artifact(session, destination, selected_kind, str(source), tags)

        try:

            self._append_artifact(session, artifact)

        except Exception:

            destination.unlink(missing_ok=True)

            raise

        return artifact

    def add_note(self, session: ResearchSession, title: str, content: str, tags: str = "",) -> ResearchArtifact:

        if not title.strip():

            raise ValueError("Note title is required")

        if not content.strip():

            raise ValueError("Note content is required")

        directory = self.session_directory(session)
        directory.mkdir(parents=True, exist_ok=True)
        destination = self._available_path(directory, f"{_slug(title)}.txt")
        temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.part")

        try:

            temporary.write_text(content.rstrip() + "\n", encoding="utf-8")
            temporary.replace(destination)

        except Exception:

            temporary.unlink(missing_ok=True)

            raise

        artifact = self._artifact(

            session,
            destination,
            "Notes",
            "Research Workspace",
            tags,
            title.strip(),

        )

        try:

            self._append_artifact(session, artifact)

        except Exception:

            destination.unlink(missing_ok=True)

            raise

        return artifact

    def delete_artifact(self, artifact: ResearchArtifact,) -> None:

        with self._lock:

            content = self._read()
            artifacts = self._dictionaries(content["artifacts"])

            if not any(value.get("id") == artifact.id for value in artifacts):

                raise ValueError("Research artifact was not found")

            path = self.artifact_path(artifact)
            temporary = path.with_name(f".{path.name}.{uuid4().hex}.removed")

            if path.exists():

                path.replace(temporary)

            try:

                content["artifacts"] = [value for value in artifacts if value.get("id") != artifact.id]
                self._touch_session(content, artifact.session_id)
                self._write(content)

            except Exception:

                if temporary.exists():

                    temporary.replace(path)

                raise

            temporary.unlink(missing_ok=True)

    def artifact_path(self, artifact: ResearchArtifact,) -> Path:

        path = (self.root / artifact.path).resolve()

        if not path.is_relative_to(self.root):

            raise ValueError("Artifact path escapes the research workspace")

        return path

    def session_directory(self, session: ResearchSession,) -> Path:

        if re.fullmatch(r"[a-z0-9_-]+", session.id) is None:

            raise ValueError("Invalid research session identifier")

        return self.root / "sessions" / session.id

    def export_manifest(self, session: ResearchSession, destination: Path,) -> Path:

        destination = destination.expanduser().resolve()

        if destination.suffix.casefold() != ".json":

            destination = destination.with_suffix(".json")

        snapshot = self.snapshot()
        current = next((item for item in snapshot.sessions if item.id == session.id), None)

        if current is None:

            raise ValueError("Research session was not found")

        artifacts = [

            asdict(item)
            for item in snapshot.artifacts
            if item.session_id == session.id

        ]
        payload = {

            "version": WORKSPACE_VERSION,
            "session": asdict(current),
            "artifacts": artifacts,

        }
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.part")

        try:

            temporary.write_text(

                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",

            )
            temporary.replace(destination)

        except Exception:

            temporary.unlink(missing_ok=True)

            raise

        return destination

    @staticmethod
    def infer_type(path: Path,) -> str:

        suffix = path.suffix.casefold()

        for kind, extensions in TYPE_EXTENSIONS.items():

            if suffix in extensions:

                return kind

        return "Captures"

    def _artifact(self, session: ResearchSession, path: Path, kind: str, source: str, tags: str, name: str = "",) -> ResearchArtifact:

        relative = path.resolve().relative_to(self.root).as_posix()

        return ResearchArtifact(

            _identifier(name or path.name),
            session.id,
            name or path.name,
            kind,
            source,
            relative,
            path.stat().st_size,
            _sha256(path),
            tags.strip(),
            _now(),

        )

    def _append_artifact(self, session: ResearchSession, artifact: ResearchArtifact,) -> None:

        with self._lock:

            content = self._read()

            if not self._touch_session(content, session.id):

                raise ValueError("Research session was not found")

            content["artifacts"].append(asdict(artifact))
            self._write(content)

    @staticmethod
    def _touch_session(content: dict[str, Any], identifier: str,) -> bool:

        for value in content["sessions"]:

            if isinstance(value, dict) and value.get("id") == identifier:

                value["updated_at"] = _now()

                return True

        return False

    def _read(self,) -> dict[str, Any]:

        if not self.index.is_file():

            return {

                "version": WORKSPACE_VERSION,
                "sessions": [],
                "artifacts": [],

            }

        try:

            content = json.loads(self.index.read_text(encoding="utf-8"))

        except (OSError, json.JSONDecodeError) as error:

            raise RuntimeError(f"Unable to read the research workspace: {error}") from error

        if (

            not isinstance(content, dict)
            or not isinstance(content.get("sessions"), list)
            or not isinstance(content.get("artifacts"), list)

        ):

            raise RuntimeError("The research workspace index is invalid")

        return content

    def _write(self, content: dict[str, Any],) -> None:

        self.root.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(prefix=".workspace.", dir=self.root)
        temporary = Path(temporary_name)

        try:

            with os.fdopen(descriptor, "w", encoding="utf-8") as output:

                json.dump(content, output, indent=2, ensure_ascii=False)
                output.write("\n")

            temporary.replace(self.index)

        except Exception:

            temporary.unlink(missing_ok=True)

            raise

    @staticmethod
    def _dictionaries(values: list[object],) -> list[dict[str, Any]]:

        return [value for value in values if isinstance(value, dict)]

    @staticmethod
    def _available_path(directory: Path, name: str,) -> Path:

        safe_name = Path(name).name or "artifact"
        destination = directory / safe_name
        suffix = destination.suffix
        stem = destination.stem
        index = 2

        while destination.exists():

            destination = directory / f"{stem}-{index}{suffix}"
            index += 1

        return destination
