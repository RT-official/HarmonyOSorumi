from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable


# O modo progress do FFmpeg publica um campo por linha. A contagem permite
# atualizar a interface sem depender do texto comum do encoder.
FRAME_PATTERN = re.compile(r"^frame=(\d+)$")


@dataclass(frozen=True, slots=True)
class ScreenRecordingSnapshot:
    """Expõe o estado atual da gravação para a thread da interface."""

    state: str
    path: Path | None
    started_at: float
    duration: float
    frames: int
    fps: int
    size: int
    error: str

    @property
    def elapsed(self) -> float:

        if self.state in {"Starting", "Recording", "Stopping"} and self.started_at:
            return max(self.duration, time.monotonic() - self.started_at)

        return self.duration


class ScreenRecordingProvider:
    """Grava a janela SDL do QEMU em um arquivo MP4."""

    def __init__(self, root: Path, on_change: Callable[[], None] | None = None,) -> None:

        self.root = root.resolve()
        self.on_change = on_change
        self._lock = threading.RLock()
        self._process: subprocess.Popen[str] | None = None
        self._worker: threading.Thread | None = None
        self._state = "Stopped"
        self._path: Path | None = None
        self._temporary: Path | None = None
        self._started_at = 0.0
        self._duration = 0.0
        self._frames = 0
        self._fps = 30
        self._error = ""

    def start(self, qemu_pid: int, fps: int = 30,) -> Path:

        with self._lock:

            if self._state in {"Starting", "Recording", "Stopping"}:
                raise RuntimeError("A screen recording session is already active")

        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            raise RuntimeError("FFmpeg was not found in PATH")

        fps = min(60, max(1, int(fps)))
        destination = (
            self.root
            / "runtime"
            / "gui"
            / "recordings"
            / f"screen-{datetime.now():%Y%m%d-%H%M%S}.mp4"
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f"{destination.stem}.part{destination.suffix}")
        command = self._command(ffmpeg, qemu_pid, fps, temporary)
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

        try:
            process = subprocess.Popen(

                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creation_flags,

            )
        except OSError as error:
            raise RuntimeError(f"Unable to start FFmpeg: {error}") from error

        with self._lock:
            self._process = process
            self._state = "Recording"
            self._path = destination
            self._temporary = temporary
            self._started_at = time.monotonic()
            self._duration = 0.0
            self._frames = 0
            self._fps = fps
            self._error = ""
            self._worker = threading.Thread(

                target=self._monitor,
                args=(process, temporary, destination),
                name="harmony-screen-recorder",
                daemon=True,

            )
            self._worker.start()

        self._notify()

        return destination

    def stop(self,) -> Path | None:

        with self._lock:
            process = self._process
            worker = self._worker

            if process is None:
                return self._path

            self._state = "Stopping"

        self._notify()

        # O comando q permite que o muxer grave o índice final antes de sair.
        if process.poll() is None and process.stdin is not None:

            try:
                process.stdin.write("q\n")
                process.stdin.flush()
            except (BrokenPipeError, OSError):
                pass

        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=8)

        if process.poll() is None:
            process.terminate()

            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)

        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=3)

        snapshot = self.snapshot()
        if snapshot.state == "Failed":
            raise RuntimeError(snapshot.error)

        return snapshot.path

    def snapshot(self,) -> ScreenRecordingSnapshot:

        with self._lock:
            path = self._temporary if self._state in {"Recording", "Stopping"} else self._path
            size = 0

            if path is not None:

                try:
                    size = path.stat().st_size
                except OSError:
                    pass

            return ScreenRecordingSnapshot(

                self._state,
                self._path,
                self._started_at,
                self._duration,
                self._frames,
                self._fps,
                size,
                self._error,

            )

    def export(self, destination: Path,) -> Path:

        snapshot = self.snapshot()
        if snapshot.state in {"Starting", "Recording", "Stopping"}:
            raise RuntimeError("Stop the screen recording before exporting it")

        if snapshot.path is None or not snapshot.path.is_file():
            raise RuntimeError("No screen recording is available")

        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() != ".mp4":
            destination = destination.with_suffix(".mp4")

        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination != snapshot.path:
            shutil.copy2(snapshot.path, destination)

        return destination

    def _monitor(self, process: subprocess.Popen[str], temporary: Path, destination: Path,) -> None:

        messages: list[str] = []
        if process.stderr is not None:

            for line in process.stderr:
                value = line.strip()
                match = FRAME_PATTERN.match(value)

                if match is not None:

                    with self._lock:
                        self._frames = int(match.group(1))

                elif value.startswith("out_time_us="):

                    try:
                        duration = int(value.partition("=")[2]) / 1_000_000.0
                    except ValueError:
                        continue

                    with self._lock:
                        self._duration = max(self._duration, duration)

                elif value and not value.startswith(("progress=", "fps=", "bitrate=", "total_size=", "out_time")):
                    messages.append(value)
                    messages = messages[-8:]

        return_code = process.wait()
        error = ""

        try:

            if return_code == 0 and temporary.is_file() and temporary.stat().st_size:
                temporary.replace(destination)
            elif return_code != 0:
                error = "\n".join(messages) or f"FFmpeg stopped with exit code {return_code}"
            else:
                error = "FFmpeg did not produce a video file"

        except OSError as exception:
            error = str(exception)

        with self._lock:

            if self._started_at:
                self._duration = max(self._duration, time.monotonic() - self._started_at)

            self._process = None
            self._worker = None
            self._temporary = None
            self._state = "Failed" if error else "Stopped"
            self._error = error

        self._notify()

    def _command(self, ffmpeg: str, qemu_pid: int, fps: int, destination: Path,) -> list[str]:

        common = [

            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-progress",
            "pipe:2",
            "-nostats",
            "-y",

        ]

        if os.name == "nt":
            from harmony.windows import find_qemu_window

            window = find_qemu_window(qemu_pid)
            source = [

                "-f",
                "gdigrab",
                "-framerate",
                str(fps),
                "-draw_mouse",
                "0",
                "-i",
                f"title={window.title}",

            ]
        else:
            window_id = self._linux_window_id(qemu_pid)
            display = os.environ.get("DISPLAY")

            if not display:
                raise RuntimeError("DISPLAY is not available for screen recording")

            source = [

                "-f",
                "x11grab",
                "-framerate",
                str(fps),
                "-draw_mouse",
                "0",
                "-window_id",
                window_id,
                "-i",
                display,

            ]

        return [

            *common,
            *source,
            "-vf",
            "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(destination),

        ]

    @staticmethod
    def _linux_window_id(qemu_pid: int,) -> str:

        try:
            result = subprocess.run(

                ["wmctrl", "-lp"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,

            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f"Unable to enumerate desktop windows: {error}") from error

        candidates: list[tuple[bool, str]] = []
        for line in result.stdout.splitlines():
            fields = line.split(None, 4)

            if len(fields) < 4 or not fields[2].isdigit() or int(fields[2]) != qemu_pid:
                continue

            window_id = fields[0]
            title = fields[4] if len(fields) == 5 else ""

            try:
                details = subprocess.run(

                    ["xwininfo", "-id", window_id],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=3,
                    check=False,

                )
            except (OSError, subprocess.TimeoutExpired) as error:
                raise RuntimeError(f"Unable to inspect the QEMU window: {error}") from error

            if "Map State: IsViewable" in details.stdout:
                # A janela interna chamada QEMU não inclui barra de título ou bordas.
                candidates.append((title == "QEMU", window_id))

        if candidates:
            candidates.sort(reverse=True)
            return candidates[0][1]

        if result.stdout:
            raise RuntimeError("Restore the QEMU window before starting screen recording")

        raise RuntimeError(f"QEMU window was not found for PID {qemu_pid}")

    def _notify(self,) -> None:

        if self.on_change is not None:
            self.on_change()
