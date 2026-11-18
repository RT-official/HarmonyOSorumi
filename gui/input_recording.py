from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from harmony.hdc import connect_hdc, hdc_target, open_hdc_shell, receive_hdc_file

# Apesar da extensão CSV, o utilitário grava um objeto JSON completo em cada
# linha. O nome e o caminho são definidos internamente pelo uiRecord.
RECORD_PATH = "/data/local/tmp/record.csv"

KEYBOARD_ACTIONS = { "back", "home", "power", "key", "keyevent", "inputtext", "text" }

@dataclass(frozen=True, slots=True)
class InputEvent:
    """Representa uma operação preservada pelo gravador nativo do HarmonyOS."""

    sequence: int
    kind: str
    action: str
    start_x: int | None
    start_y: int | None
    end_x: int | None
    end_y: int | None
    duration_ms: float
    state: str
    raw: dict[str, Any]

    @property
    def coordinates(self) -> str:

        if self.start_x is None or self.start_y is None:
            return "-"

        if self.end_x is None or self.end_y is None or (self.start_x, self.start_y) == (self.end_x, self.end_y):
            return f"{self.start_x}, {self.start_y}"

        return f"{self.start_x}, {self.start_y} -> {self.end_x}, {self.end_y}"

    def matches(self, query: str, mode: str) -> bool:

        if mode == "Touch only" and self.kind != "Touch":
            return False

        if mode == "Keyboard only" and self.kind != "Keyboard":
            return False

        value = query.strip().casefold()
        if not value:
            return True

        fields = (self.kind, self.action, self.coordinates, self.state)

        return any(value in field.casefold() for field in fields)

    def replay_command(self) -> str:
        """Reconstrói somente comandos documentados pelo uiInput do guest."""

        action = self.action.casefold()
        if action in {"back", "home", "power"}:
            return f"uitest uiInput keyEvent {action.title()}"

        if action in {"click", "doubleclick", "longclick"}:

            if self.start_x is None or self.start_y is None:
                raise RuntimeError(f"The {self.action} event has no coordinates")

            command = {"doubleclick": "doubleClick", "longclick": "longClick"}.get(action, "click")

            return f"uitest uiInput {command} {self.start_x} {self.start_y}"
        if action in {"swipe", "drag", "fling"}:

            coordinates = (self.start_x, self.start_y, self.end_x, self.end_y)
            if any(value is None for value in coordinates):
                raise RuntimeError(f"The {self.action} event has incomplete coordinates")

            velocity = self._velocity()
            return f"uitest uiInput {action} {self.start_x} {self.start_y} {self.end_x} {self.end_y} {velocity}"

        raise RuntimeError(f"Replay is not supported for the {self.action} event")

    def _velocity(self) -> int:

        try:
            value = int(float(self.raw.get("VELO", 600)))
        except (TypeError, ValueError):
            value = 600

        return min(40_000, max(200, value))


@dataclass(frozen=True, slots=True)
class RecordingSnapshot:
    """Expõe uma cópia consistente da sessão para a thread da interface."""

    state: str
    events: tuple[InputEvent, ...]
    started_at: float
    error: str

    @property
    def elapsed(self) -> float:
        return max(0.0, time.monotonic() - self.started_at) if self.started_at else 0.0


class InputRecordingProvider:
    """Controla a gravação e o replay sem instrumentar aplicações do guest."""

    def __init__(self, binary: Path, port: int, capacity: int = 10_000, on_change: Callable[[], None] | None = None,) -> None:

        self.binary = binary
        self.port = port
        self.capacity = max(100, capacity)
        self.on_change = on_change
        self._events: deque[InputEvent] = deque(maxlen=self.capacity)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._recorder: subprocess.Popen[str] | None = None
        self._state = "Stopped"
        self._error = ""
        self._started_at = 0.0
        self._seen = 0

    def start(self) -> None:

        with self._lock:
            if self._state not in {"Stopped", "Failed"}:
                raise RuntimeError("An input recording session is already active")

            self._events.clear()
            self._seen = 0
            self._state = "Starting"
            self._error = ""
            self._started_at = time.monotonic()
            self._stop.clear()
            self._worker = threading.Thread(target=self._run, name="harmony-input-recorder", daemon=True)
            self._worker.start()

        self._notify()

    def stop(self) -> None:

        with self._lock:

            if self._state == "Stopped":
                return

            self._state = "Stopping"

        self._stop.set()

        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=8)

        if worker is not None and worker.is_alive():

            with self._lock:
                recorder = self._recorder

            if recorder is not None:
                self._terminate_recorder(recorder)

            worker.join(timeout=4)

        if worker is not None and worker.is_alive():
            raise RuntimeError("The HarmonyOS input recorder did not stop")

        with self._lock:
            self._recorder = None
            self._worker = None
            self._state = "Stopped"

        self._notify()

    def clear(self) -> None:

        with self._lock:
            self._events.clear()
            self._seen = 0

        self._notify()

    def snapshot(self) -> RecordingSnapshot:

        with self._lock:
            return RecordingSnapshot(self._state, tuple(self._events), self._started_at, self._error)

    def replay(self, events: Iterable[InputEvent], delay: float = 0.15) -> int:

        commands = [event.replay_command() for event in events]
        for index, command in enumerate(commands):

            if index and delay:
                time.sleep(delay)

            open_hdc_shell(self.binary, self.port, [command])

        return len(commands)

    def capture_screen(self, destination: Path) -> Path:

        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() != ".png":
            destination = destination.with_suffix(".png")

        destination.parent.mkdir(parents=True, exist_ok=True)
        remote = f"/data/local/tmp/harmony-screen-{time.time_ns()}.png"

        try:
            open_hdc_shell(self.binary, self.port, [f"uitest screenCap -p {remote} -d 0"])
            receive_hdc_file(self.binary, self.port, remote, destination)
        finally:
            try:
                open_hdc_shell(self.binary, self.port, [f"rm -f {remote}"])
            except Exception:
                pass

        return destination

    @staticmethod
    def export_json(destination: Path, events: Iterable[InputEvent]) -> Path:

        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() != ".json":
            destination = destination.with_suffix(".json")

        destination.parent.mkdir(parents=True, exist_ok=True)
        payload = {"format": 1, "events": [asdict(event) for event in events]}
        destination.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        return destination

    def _run(self) -> None:

        recorder: subprocess.Popen[str] | None = None
        try:

            connect_hdc(self.binary, self.port)
            open_hdc_shell(self.binary, self.port, [f"rm -f {RECORD_PATH}"])
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            recorder = subprocess.Popen(

                # Evita a resolução síncrona de widgets nos callbacks de toque.
                [str(self.binary), "-t", hdc_target(self.port), "shell", "uitest uiRecord record point"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creation_flags,

            )

            # O uiRecord mantém o stdout aberto durante toda a sessão. A
            # leitura separada impede que o pipe cheio bloqueie o gravador.
            output_reader = threading.Thread(

                target=self._drain_output,
                args=(recorder,),
                name="harmony-input-recorder-output",
                daemon=True,

            )

            output_reader.start()

            with self._lock:
                self._recorder = recorder
                self._state = "Running"

            self._notify()

            while not self._stop.wait(0.2):

                if recorder.poll() is not None:
                    raise RuntimeError(f"HarmonyOS input recorder stopped with exit code {recorder.returncode}")

        except Exception as error:

            if not self._stop.is_set():
                with self._lock:
                    self._state = "Failed"
                    self._error = str(error)

                self._notify()
        finally:

            if recorder is not None and recorder.poll() is None:
                self._terminate_recorder(recorder)

            self._read_events()

            with self._lock:
                self._recorder = None
                if self._state not in {"Failed", "Stopped"}:
                    self._state = "Stopped"

            self._notify()

    def _read_events(self) -> None:

        # O conteúdo só é persistido quando o uiRecord recebe Ctrl+C. A leitura
        # direta evita reconectar o target enquanto a sessão HDC está aberta.
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:

            result = subprocess.run(

                [str(self.binary), "-t", hdc_target(self.port), "shell", f"cat {RECORD_PATH} 2>/dev/null || true"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,
                creationflags=creation_flags,

            )

        except (OSError, subprocess.TimeoutExpired):
            return

        if result.returncode != 0:
            return

        payloads: list[dict[str, Any]] = []
        for line in result.stdout.splitlines():
            try:

                value = json.loads(line)

            except json.JSONDecodeError:
                continue

            if isinstance(value, dict):
                payloads.append(value)

        new_payloads = payloads[self._seen:]
        if not new_payloads:
            return

        with self._lock:
            for sequence, payload in enumerate(new_payloads, start=self._seen + 1):
                self._events.append(self._event(sequence, payload))

            self._seen = len(payloads)

        self._notify()

    def _event(self, sequence: int, payload: dict[str, Any]) -> InputEvent:

        action = str(payload.get("OP_TYPE", "unknown"))
        fingers = payload.get("fingerList")
        finger = fingers[0] if isinstance(fingers, list) and fingers and isinstance(fingers[0], dict) else {}
        kind = "Keyboard" if action.casefold() in KEYBOARD_ACTIONS else "Touch"
        state = str(finger.get("W1_ID") or payload.get("ABILITY") or payload.get("BUNDLE") or "-")
        try:

            duration_ms = float(payload.get("duration", 0.0)) / 1_000_000.0

        except (TypeError, ValueError):

            duration_ms = 0.0

        return InputEvent(

            sequence=sequence,
            kind=kind,
            action=action,
            start_x=self._integer(finger.get("X_POSI")),
            start_y=self._integer(finger.get("Y_POSI")),
            end_x=self._integer(finger.get("X2_POSI")),
            end_y=self._integer(finger.get("Y2_POSI")),
            duration_ms=duration_ms,
            state=state,
            raw=payload,

        )

    @staticmethod
    def _integer(value: Any) -> int | None:

        try:

            return int(value)
        except (TypeError, ValueError):

            return None

    @staticmethod
    def _terminate_recorder(recorder: subprocess.Popen[str]) -> None:

        if recorder.poll() is not None:
            return

        if recorder.stdin is not None:
            try:

                # O caractere de interrupção solicita ao utilitário que grave
                # /data/local/tmp/record.csv antes do processo ser encerrado.
                recorder.stdin.write("\x03")
                recorder.stdin.flush()

            except (BrokenPipeError, OSError):
                pass

        time.sleep(1.0)
        recorder.terminate()

        try:
            recorder.wait(timeout=2)
        except subprocess.TimeoutExpired:
            recorder.kill()
            recorder.wait(timeout=1)

    def _drain_output(self, recorder: subprocess.Popen[str]) -> None:

        if recorder.stdout is None:
            return

        for _line in recorder.stdout:
            pass

    def _notify(self) -> None:

        if self.on_change is not None:
            self.on_change()
