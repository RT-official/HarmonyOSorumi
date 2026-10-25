from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

from harmony.hdc import (

    HdcCommandError,
    command_output,
    open_hdc_shell,
    read_sceneboard_state,
    send_hdc_file,
    swipe_harmony_lock_screen,

)
from harmony.paths import ProjectPaths
from harmony.sceneboard import SceneBoardFocus


WALLPAPER_FILES = (

    "wallpaperdefault.jpeg",
    "wallpaperlockdefault.jpeg",

)

JPEG_START = b"\xff\xd8\xff"
JPEG_END = b"\xff\xd9"
SHA256_PATTERN = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", re.IGNORECASE)
WALLPAPER_SERVICE_MARKER = "WallpaperManagerService"
SCENEBOARD_PROCESS = "com.ohos.sceneboard"
TELEPORT_WALLPAPER_WIDTH = 1344
TELEPORT_WALLPAPER_HEIGHT = 2772
TELEPORT_BOTTOM_SAFE_AREA = 0.08
WALLPAPER_TRANSFORM_VERSION = 2


class WallpaperPreparationError(RuntimeError):
    """Indica que os wallpapers locais ou sua instalação no guest são inválidos."""


def file_sha256(path: Path,) -> str:

    digest = hashlib.sha256()

    with path.open("rb") as stream:

        for block in iter(lambda: stream.read(1024 * 1024), b""):

            digest.update(block)

    return digest.hexdigest()


def validate_wallpaper(path: Path,) -> str:
    """Valida o JPEG antes de qualquer alteração no guest."""

    try:

        size = path.stat().st_size

        if size < len(JPEG_START) + len(JPEG_END):

            raise WallpaperPreparationError(f"[X] wallpaper is empty or truncated: {path}")

        with path.open("rb") as stream:

            header = stream.read(len(JPEG_START))
            stream.seek(-len(JPEG_END), 2)
            trailer = stream.read(len(JPEG_END))

    except OSError as error:

        raise WallpaperPreparationError(f"[X] unable to read wallpaper: {path}: {error}") from error

    if header != JPEG_START or trailer != JPEG_END:

        raise WallpaperPreparationError(f"[X] wallpaper is not a complete JPEG file: {path}")

    try:

        return file_sha256(path)

    except OSError as error:

        raise WallpaperPreparationError(f"[X] unable to hash wallpaper: {path}: {error}") from error


def wallpaper_crop_box(width: int, height: int,) -> tuple[int, int, int, int]:
    """Calcula um recorte vertical ancorado à direita da composição original."""

    if width <= 0 or height <= 0:

        raise WallpaperPreparationError(f"[X] invalid wallpaper dimensions: {width}x{height}")

    target_ratio = TELEPORT_WALLPAPER_WIDTH / TELEPORT_WALLPAPER_HEIGHT
    source_ratio = width / height

    if source_ratio > target_ratio:

        crop_width = max(1, round(height * target_ratio))
        left = width - crop_width

        return left, 0, width, height

    crop_height = max(1, round(width / target_ratio))
    top = max(0, (height - crop_height) // 2)

    return 0, top, width, top + crop_height


def prepare_wallpaper(paths: ProjectPaths, source: Path,) -> tuple[Path, str]:
    """
    Gera o JPEG usado pelo device sem modificar a arte original do projeto.
    A ancoragem à direita preserva a personagem e a marca HarmonyOS presentes
    na composição horizontal.
    """

    source_digest = validate_wallpaper(source)
    cache_key = (

        f"{source_digest}:"
        f"{TELEPORT_WALLPAPER_WIDTH}x{TELEPORT_WALLPAPER_HEIGHT}:"
        f"{WALLPAPER_TRANSFORM_VERSION}"

    )
    output = paths.wallpaper_runtime / source.name
    marker = output.with_suffix(output.suffix + ".source")

    try:

        if output.is_file() and marker.is_file() and marker.read_text(encoding="ascii") == cache_key:

            return output, validate_wallpaper(output)

        from PIL import Image, ImageOps

    except ImportError as error:

        raise WallpaperPreparationError(
            "[X] Pillow is required to prepare wallpapers for the Teleport display"
        ) from error

    except OSError as error:

        raise WallpaperPreparationError(f"[X] unable to inspect the wallpaper cache: {error}") from error

    paths.wallpaper_runtime.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".part")
    marker_temporary = marker.with_suffix(marker.suffix + ".part")
    temporary.unlink(missing_ok=True)
    marker_temporary.unlink(missing_ok=True)

    try:

        with Image.open(source) as image:

            image = ImageOps.exif_transpose(image).convert("RGB")
            image = image.crop(wallpaper_crop_box(*image.size))
            image = image.resize(

                (TELEPORT_WALLPAPER_WIDTH, TELEPORT_WALLPAPER_HEIGHT),
                Image.Resampling.LANCZOS,

            )
            safe_area = round(TELEPORT_WALLPAPER_HEIGHT * TELEPORT_BOTTOM_SAFE_AREA)
            bottom = image.crop(

                (
                    0,
                    TELEPORT_WALLPAPER_HEIGHT - 1,
                    TELEPORT_WALLPAPER_WIDTH,
                    TELEPORT_WALLPAPER_HEIGHT,
                )

            ).resize((TELEPORT_WALLPAPER_WIDTH, safe_area))
            shifted = Image.new("RGB", image.size)
            shifted.paste(

                image.crop((0, safe_area, TELEPORT_WALLPAPER_WIDTH, TELEPORT_WALLPAPER_HEIGHT)),
                (0, 0),

            )
            shifted.paste(bottom, (0, TELEPORT_WALLPAPER_HEIGHT - safe_area))
            image = shifted
            image.save(temporary, format="JPEG", quality=95, subsampling=0, optimize=True)

        validate_wallpaper(temporary)
        marker_temporary.write_text(cache_key, encoding="ascii")
        temporary.replace(output)
        marker_temporary.replace(marker)

        return output, file_sha256(output)

    except (OSError, ValueError) as error:

        temporary.unlink(missing_ok=True)
        marker_temporary.unlink(missing_ok=True)

        raise WallpaperPreparationError(f"[X] unable to resize wallpaper {source}: {error}") from error


def guest_file_sha256(binary: Path, port: int, destination: str,) -> str | None:
    """Consulta o hash no guest sem tratar a ausência do arquivo como erro."""

    result = open_hdc_shell(

        binary,
        port,
        [f"if test -f {destination}; then sha256sum {destination}; else echo WALLPAPER_MISSING; fi"],

    )
    match = SHA256_PATTERN.search(command_output(result))

    return match.group(0).lower() if match is not None else None


def install_wallpaper(binary: Path, port: int, source: Path, destination: str, transfer_timeout: float,) -> None:
    """Substitui o arquivo em /etc somente depois da transferência completa."""

    transfer = f"/data/local/tmp/.{source.name}.harmony-part"
    temporary = f"/etc/.{source.name}.harmony-part"

    try:

        send_hdc_file(binary, port, source, transfer, transfer_timeout)
        open_hdc_shell(

            binary,
            port,
            [
                f"mount -o remount,rw / || exit $?; "
                f"install_result=0; "
                f"cp {transfer} {temporary} && "
                f"chmod 0644 {temporary} && "
                f"chown 0:0 {temporary} && "
                f"mv -f {temporary} {destination} || install_result=$?; "
                f"readonly_result=0; "
                f"mount -o remount,ro / || readonly_result=$?; "
                f"rm -f {transfer}; "
                f"if test $install_result -ne 0; then exit $install_result; fi; "
                f"exit $readonly_result"
            ],

        )

    except HdcCommandError as error:

        try:

            open_hdc_shell(

                binary,
                port,
                [
                    f"mount -o remount,rw /; "
                    f"rm -f {temporary}; "
                    f"mount -o remount,ro /; "
                    f"rm -f {transfer}"
                ],

            )

        except HdcCommandError:

            pass

        raise WallpaperPreparationError(f"[X] unable to install wallpaper {source.name}: {error}") from error


def reload_wallpaper_service(binary: Path, port: int, timeout: float = 20,) -> None:
    """Reinicia o serviço para publicar os novos defaults no mesmo boot."""

    if timeout <= 0:

        raise WallpaperPreparationError(f"[X] invalid wallpaper service timeout: {timeout}")

    try:

        open_hdc_shell(

            binary,
            port,
            ["begetctl stop_service wallpaper_service; begetctl start_service wallpaper_service"],

        )

    except HdcCommandError as error:

        raise WallpaperPreparationError(f"[X] unable to restart the wallpaper service: {error}") from error

    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:

        try:

            result = open_hdc_shell(

                binary,
                port,
                ["hidumper -s WallpaperManagerService -a '-all'"],

            )

            if WALLPAPER_SERVICE_MARKER in command_output(result):

                return

        except HdcCommandError:

            pass

        time.sleep(min(1, max(0, deadline - time.monotonic())))

    raise WallpaperPreparationError("[X] wallpaper service did not become ready after restart")


def sceneboard_processes(binary: Path, port: int,) -> set[int]:
    """Consulta os processos principais do SceneBoard sem usar comandos do host."""

    result = open_hdc_shell(binary, port, [f"pidof {SCENEBOARD_PROCESS} || true"])

    return {

        int(value)
        for value in command_output(result).split()
        if value.isdecimal() and int(value) > 0

    }


def reload_sceneboard(binary: Path, port: int, timeout: float = 45,) -> None:
    """Permite que o App Manager recrie o launcher com a nova textura."""

    if timeout <= 0:

        raise WallpaperPreparationError(f"[X] invalid SceneBoard reload timeout: {timeout}")

    try:

        previous = sceneboard_processes(binary, port)

        if not previous:

            # During the first boot the defaults are already in place before
            # SceneBoard starts, so there is no running process to reload.
            return

        open_hdc_shell(

            binary,
            port,
            [f"kill -TERM {' '.join(str(identifier) for identifier in sorted(previous))}"],

        )

    except HdcCommandError as error:

        raise WallpaperPreparationError(f"[X] unable to restart SceneBoard: {error}") from error

    deadline = time.monotonic() + timeout
    restarted_at: float | None = None
    last_swipe = 0.0
    swipe_attempted = False

    while time.monotonic() < deadline:

        try:

            current = sceneboard_processes(binary, port)

            if current and current.isdisjoint(previous):

                if restarted_at is None:

                    restarted_at = time.monotonic()

                state = read_sceneboard_state(binary, port)

                if state.lock_screen_visible or state.focus == SceneBoardFocus.LOCK_SCREEN:

                    now = time.monotonic()

                    if now - last_swipe >= 3:

                        swipe_harmony_lock_screen(binary, port)
                        last_swipe = now
                        swipe_attempted = True

                elif state.focus == SceneBoardFocus.DESKTOP and swipe_attempted:

                    return

                if (

                    time.monotonic() - restarted_at >= 15
                    and state.focus == SceneBoardFocus.DESKTOP

                ):

                    return

        except HdcCommandError:

            pass

        time.sleep(min(1, max(0, deadline - time.monotonic())))

    raise WallpaperPreparationError("[X] SceneBoard did not restart after the wallpaper change")


def ensure_harmony_wallpapers(paths: ProjectPaths, binary: Path, port: int, transfer_timeout: float = 180,) -> bool:
    """
    Mantém os wallpapers do projeto em /etc antes da preparação do ArkWebCore.
    O hash evita transferências repetidas nos boots em que o guest já possui
    exatamente os mesmos arquivos.
    """

    if transfer_timeout <= 0:

        raise WallpaperPreparationError(f"[X] invalid wallpaper transfer timeout: {transfer_timeout}")

    wallpapers: list[tuple[Path, str, str]] = []

    for name in WALLPAPER_FILES:

        source = paths.wallpaper_assets / name
        prepared, digest = prepare_wallpaper(paths, source)
        wallpapers.append((prepared, f"/etc/{name}", digest))

    installed = False

    for source, destination, digest in wallpapers:

        try:

            if guest_file_sha256(binary, port, destination) == digest:

                continue

            install_wallpaper(binary, port, source, destination, transfer_timeout)

            if guest_file_sha256(binary, port, destination) != digest:

                raise WallpaperPreparationError(f"[X] wallpaper verification failed: {destination}")

            installed = True

        except HdcCommandError as error:

            raise WallpaperPreparationError(f"[X] unable to inspect wallpaper {destination}: {error}") from error

    if installed:

        reload_wallpaper_service(binary, port)
        reload_sceneboard(binary, port)

    return installed
