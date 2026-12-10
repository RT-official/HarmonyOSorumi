from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from harmony.bootstrap import BootstrapError, prepare_harmony_guest
from harmony.browser import BrowserLaunchError, launch_browser
from harmony.config import DeviceConfigError, load_device_images, write_device_config
from harmony.device import DeviceImages
from harmony.hdc import (

    HdcCommandError,
    command_output,
    keep_harmony_display_awake,
    open_hdc_shell,
    receive_hdc_file,
    send_hdc_file,
    wait_for_hdc,

)
from harmony.host import UnsupportedHostError
from harmony.paths import ProjectPaths
from harmony.preflight import check_runtime_requirements
from harmony.qemu import HDC_HOST, HDC_HOST_PORT, QMP_HOST
from harmony.runtime import (

    RuntimePreparationError,
    bootstrap_process_is_running,
    load_active_runtime_state,
    require_hdc_binary,
    runtime_transition,
    start_bootstrap_process,
    start_qemu,
    stop_qemu,
    wait_for_bootstrap_process,

)
from harmony.session import SessionPreparationError, ensure_desktop_unlocked
from harmony.state import RuntimeStateError


def command_start(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()

    try:

        with runtime_transition(paths):
            requirements = check_runtime_requirements(paths, arguments.config, arguments.hdc_port)
            options = requirements.options

            if arguments.accelerator != "auto":

                cpu = "host" if arguments.accelerator == "kvm" else "qemu64" if arguments.accelerator == "whpx" else "max"
                options = replace(options, accelerator=arguments.accelerator, cpu=cpu)

            if arguments.cpus is not None:

                if not 1 <= arguments.cpus <= 64:

                    raise ValueError("[X] virtual CPUs must be between 1 and 64")

                options = replace(options, cpus=arguments.cpus)

            if arguments.memory_mib is not None:

                if arguments.memory_mib < 512:

                    raise ValueError("[X] memory must be at least 512 MiB")

                options = replace(options, memory_mib=arguments.memory_mib)

            state = start_qemu(

                paths,
                arguments.config,
                requirements.images,
                options,
                requirements.hdc_port,

            )

            try:

                state = start_bootstrap_process(paths, state)

            except RuntimePreparationError:

                try:

                    stop_qemu(paths)

                except (RuntimePreparationError, RuntimeStateError):

                    pass

                raise

    except (
    
        DeviceConfigError,
        RuntimePreparationError,
        RuntimeStateError,
        UnsupportedHostError,
        ValueError,
    
    ) as error:

        print(error, file=sys.stderr)

        return 1

    print(f"[OK] HarmonyOS started with QEMU PID {state.pid}")
    print(f"Bootstrap PID: {state.bootstrap_pid}")
    print(f"Bootstrap log: {paths.bootstrap_log}")
    print(f"State: {paths.state_file}")

    return 0


def command_status(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()

    try:

        state = load_active_runtime_state(paths)

    except RuntimeStateError as error:

        print(error, file=sys.stderr)

        return 1

    if state is None:

        print("HarmonyOS is stopped")

        return 0

    print(f"[OK] HarmonyOS is running with QEMU PID {state.pid}")
    print(f"Configuration: {state.config_path}")
    print(f"HDC: {HDC_HOST}:{state.hdc_port}")
    print(f"QMP: {QMP_HOST}:{state.qmp_port}")

    if state.bootstrap_pid is None:

        bootstrap = "not scheduled"

    elif bootstrap_process_is_running(state):

        bootstrap = f"running with PID {state.bootstrap_pid}"

    else:

        bootstrap = "complete"

    print(f"Bootstrap: {bootstrap}")
    print(f"Bootstrap log: {paths.bootstrap_log}")

    return 0


def command_stop(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()

    try:

        with runtime_transition(paths):
            state = stop_qemu(paths)

    except (RuntimePreparationError, RuntimeStateError) as error:

        print(error, file=sys.stderr)

        return 1

    if state is None:

        print("HarmonyOS is already stopped")

        return 0

    print(f"[OK] Termination requested for QEMU PID {state.pid}")

    return 0


def command_shell(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()

    try:

        state = load_active_runtime_state(paths)

        if state is None:

            raise RuntimePreparationError("[X] HarmonyOS is not running")

        binary = require_hdc_binary(paths)
        result = open_hdc_shell(binary, state.hdc_port, arguments.guest_command)

    except (HdcCommandError, RuntimePreparationError, RuntimeStateError) as error:

        print(error, file=sys.stderr)

        return 1

    output = command_output(result)

    if arguments.guest_command and output:

        print(output)

    return 0


def command_wait(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()

    try:

        state = load_active_runtime_state(paths)

        if state is None:

            raise RuntimePreparationError("[X] HarmonyOS is not running")

        binary = require_hdc_binary(paths)
        wait_for_hdc(binary, state.hdc_port, arguments.timeout)

    except (HdcCommandError, RuntimePreparationError, RuntimeStateError) as error:

        print(error, file=sys.stderr)

        return 1

    print(f"[OK] HDC target {HDC_HOST}:{state.hdc_port} is ready")

    return 0


def command_wake(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()

    try:

        state = load_active_runtime_state(paths)

        if state is None:

            raise RuntimePreparationError("[X] HarmonyOS is not running")

        binary = require_hdc_binary(paths)
        wait_for_hdc(binary, state.hdc_port, arguments.timeout)
        result = keep_harmony_display_awake(binary, state.hdc_port)
        ensure_desktop_unlocked(

            binary,
            state.hdc_port,
            state.pid,
            arguments.unlock_timeout,

        )

    except (HdcCommandError, RuntimePreparationError, RuntimeStateError, SessionPreparationError) as error:

        print(error, file=sys.stderr)

        return 1

    output = command_output(result)

    if output:

        print(output)

    print("[OK] HarmonyOS graphical session is ready")

    return 0


def command_prepare(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()

    try:

        state = load_active_runtime_state(paths)

        if state is None:

            raise RuntimePreparationError("[X] HarmonyOS is not running")

        binary = require_hdc_binary(paths)
        result = prepare_harmony_guest(

            paths,
            binary,
            state,
            arguments.hdc_timeout,
            arguments.transfer_timeout,
            arguments.install_timeout,
            arguments.arkweb_timeout,
            arguments.unlock_timeout,

        )

    except (BootstrapError, RuntimePreparationError, RuntimeStateError) as error:

        print(error, file=sys.stderr)

        return 1

    arkweb = "installed" if result.arkweb_installed else "already available"
    browser_status = "installed" if result.browser_installed else "already available"
    keyboard = "initialized" if result.virtual_keyboard_initialized else "already configured"
    wallpapers = "installed" if result.wallpapers_installed else "already configured"
    print(f"[OK] HarmonyOS guest is ready: ArkWebCore {arkweb}")
    print(f"Kurumi Browser: {browser_status}")
    print(f"Virtual keyboard: {keyboard}")
    print(f"Wallpapers: {wallpapers}")
    print(f"SceneBoard: {result.scene_board.focus.value}")

    return 0


def command_browser(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()

    try:

        state = load_active_runtime_state(paths)

        if state is None:

            raise RuntimePreparationError("[X] HarmonyOS is not running")

        binary = require_hdc_binary(paths)
        state = wait_for_bootstrap_process(paths, state, arguments.bootstrap_timeout)
        prepare_harmony_guest(paths, binary, state)
        browser = launch_browser(binary, state.hdc_port, arguments.timeout)

    except (BrowserLaunchError, BootstrapError, RuntimePreparationError, RuntimeStateError) as error:

        print(error, file=sys.stderr)

        return 1

    processes = ", ".join(str(pid) for pid in browser.browser_processes)
    print(f"[OK] Kurumi Browser is running with PID {processes}")
    print(f"Composer: {browser.composer_pid}")

    return 0


def command_send(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()
    source = arguments.source.expanduser().resolve()

    try:

        if not source.is_file():

            raise RuntimePreparationError(f"[X] HDC source file was not found: {source}")

        state = load_active_runtime_state(paths)

        if state is None:

            raise RuntimePreparationError("[X] HarmonyOS is not running")

        binary = require_hdc_binary(paths)
        result = send_hdc_file(

            binary,
            state.hdc_port,
            source,
            arguments.destination,
            arguments.timeout,

        )

    except (HdcCommandError, RuntimePreparationError, RuntimeStateError) as error:

        print(error, file=sys.stderr)

        return 1

    output = command_output(result)

    if output:

        print(output)

    return 0


def command_receive(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()
    destination = arguments.destination.expanduser().resolve()

    try:

        state = load_active_runtime_state(paths)

        if state is None:

            raise RuntimePreparationError("[X] HarmonyOS is not running")

        binary = require_hdc_binary(paths)

        try:

            destination.parent.mkdir(parents=True, exist_ok=True)

        except OSError as error:

            raise RuntimePreparationError(f"[X] unable to prepare HDC destination: {error}") from error

        result = receive_hdc_file(

            binary,
            state.hdc_port,
            arguments.source,
            destination,
            arguments.timeout,

        )

    except (HdcCommandError, RuntimePreparationError, RuntimeStateError) as error:

        print(error, file=sys.stderr)

        return 1

    output = command_output(result)

    if output:

        print(output)

    return 0


def command_configure(arguments: argparse.Namespace) -> int:

    images = DeviceImages(

        kernel=arguments.kernel,
        ramdisk=arguments.ramdisk,
        system=arguments.system,
        vendor=arguments.vendor,
        sys_prod=arguments.sys_prod,
        userdata=arguments.userdata,
        cache=arguments.cache,

    )

    try:

        config_path = write_device_config(arguments.config, images, arguments.force)

    except DeviceConfigError as error:

        print(error, file=sys.stderr)

        return 1

    print(f"[OK] HarmonyOS device configuration created: {config_path}")

    return 0


def command_validate(arguments: argparse.Namespace) -> int:

    try:

        load_device_images(arguments.config)

    except DeviceConfigError as error:

        print(error, file=sys.stderr)

        return 1

    print(

        f"[OK] HarmonyOS device configuration is valid: {arguments.config.resolve()}"

    )

    return 0


def command_check(arguments: argparse.Namespace) -> int:

    paths = ProjectPaths.discover()

    try:

        requirements = check_runtime_requirements(paths, arguments.config, arguments.hdc_port)

    except (

        DeviceConfigError,
        RuntimePreparationError,
        RuntimeStateError,
        UnsupportedHostError,
        ValueError,

    ) as error:

        print(error, file=sys.stderr)

        return 1

    print("[OK] HarmonyOS runtime requirements are available")
    print(f"QEMU: {requirements.qemu_binary}")
    print(f"HDC: {requirements.hdc_binary}")
    print(f"Accelerator: {requirements.options.accelerator}")
    print(f"HDC endpoint: {HDC_HOST}:{requirements.hdc_port}")

    return 0


def create_parser() -> argparse.ArgumentParser:

    parser = argparse.ArgumentParser(

        prog="harmony",
        description="Prepare and run HarmonyOS with the project QEMU build.",

    )

    commands = parser.add_subparsers(dest="command")
    configure = commands.add_parser(

        "configure",
        help="create a local HarmonyOS device configuration",

    )
    configure.add_argument(

        "config",
        type=Path,
        help="destination path for the device JSON configuration",

    )

    for name in ("kernel", "ramdisk", "system", "vendor", "sys-prod", "userdata", "cache"):

        configure.add_argument(

            f"--{name}",
            dest=name.replace("-", "_"),
            type=Path,
            required=True,
            help=f"path to the HarmonyOS {name} image",

        )

    configure.add_argument(

        "--force",
        action="store_true",
        help="replace an existing device configuration",

    )
    configure.set_defaults(handler=command_configure)

    check = commands.add_parser(

        "check",
        help="check the host and device before starting HarmonyOS",

    )
    check.add_argument(

        "config",
        type=Path,
        help="path to the device JSON configuration",

    )
    check.add_argument(

        "--hdc-port",
        type=int,
        default=HDC_HOST_PORT,
        help="host TCP port reserved for the guest HDC service",

    )
    check.set_defaults(handler=command_check)

    start = commands.add_parser(

        "start",
        help="start a managed HarmonyOS guest",

    )
    start.add_argument(

        "config",
        type=Path,
        help="path to the device JSON configuration",

    )
    start.add_argument(

        "--hdc-port",
        type=int,
        default=HDC_HOST_PORT,
        help="host TCP port forwarded to the guest HDC service",

    )
    start.add_argument(

        "--cpus",
        type=int,
        help="number of virtual CPUs assigned to HarmonyOS",

    )
    start.add_argument(

        "--memory-mib",
        type=int,
        help="guest memory in MiB",

    )
    start.add_argument(

        "--accelerator",
        choices=("auto", "kvm", "whpx", "tcg"),
        default="auto",
        help="QEMU accelerator selected for this instance",

    )
    start.set_defaults(handler=command_start)

    status = commands.add_parser(

        "status",
        help="show the managed HarmonyOS guest status",

    )
    status.set_defaults(handler=command_status)

    wait = commands.add_parser(

        "wait",
        help="wait for the HarmonyOS HDC target",

    )
    wait.add_argument(

        "--timeout",
        type=float,
        default=180,
        help="maximum HDC readiness time in seconds",

    )
    wait.set_defaults(handler=command_wait)

    wake = commands.add_parser(

        "wake",
        help="wake the HarmonyOS display and keep it active",

    )
    wake.add_argument(

        "--timeout",
        type=float,
        default=30,
        help="maximum HDC readiness time in seconds",

    )
    wake.add_argument(

        "--unlock-timeout",
        type=float,
        default=180,
        help="maximum SceneBoard unlock time in seconds",

    )
    wake.set_defaults(handler=command_wake)

    prepare = commands.add_parser(

        "prepare",
        help="prepare services and the graphical session after boot",

    )
    prepare.add_argument(

        "--hdc-timeout",
        type=float,
        default=180,
        help="maximum HDC readiness time in seconds",

    )
    prepare.add_argument(

        "--transfer-timeout",
        type=float,
        default=300,
        help="maximum ArkWeb module transfer time in seconds",

    )
    prepare.add_argument(

        "--install-timeout",
        type=float,
        default=180,
        help="maximum ArkWeb package installation time in seconds",

    )
    prepare.add_argument(

        "--arkweb-timeout",
        type=float,
        default=30,
        help="maximum ArkWeb publication time in seconds",

    )
    prepare.add_argument(

        "--unlock-timeout",
        type=float,
        default=180,
        help="maximum SceneBoard unlock time in seconds",

    )
    prepare.set_defaults(handler=command_prepare)

    browser = commands.add_parser(

        "browser",
        help="prepare the guest and start Kurumi Browser",

    )
    browser.add_argument(

        "--bootstrap-timeout",
        type=float,
        default=900,
        help="maximum automatic bootstrap wait time in seconds",

    )
    browser.add_argument(

        "--timeout",
        type=float,
        default=180,
        help="maximum Kurumi Browser startup time in seconds",

    )
    browser.set_defaults(handler=command_browser)

    shell = commands.add_parser(

        "shell",
        help="open an interactive HDC shell or run a guest command",

    )
    shell.add_argument(

        "guest_command",
        nargs=argparse.REMAINDER,
        help="optional command and arguments executed inside the guest",

    )
    shell.set_defaults(handler=command_shell)

    send = commands.add_parser(

        "send",
        help="send a host file to the HarmonyOS guest",

    )
    send.add_argument(

        "source",
        type=Path,
        help="path to the host file",

    )
    send.add_argument(

        "destination",
        help="destination path inside the guest",

    )
    send.add_argument(

        "--timeout",
        type=float,
        default=180,
        help="maximum transfer time in seconds",

    )
    send.set_defaults(handler=command_send)

    receive = commands.add_parser(

        "recv",
        help="receive a HarmonyOS guest file on the host",

    )
    receive.add_argument(

        "source",
        help="path to the file inside the guest",

    )
    receive.add_argument(

        "destination",
        type=Path,
        help="destination path on the host",

    )
    receive.add_argument(

        "--timeout",
        type=float,
        default=180,
        help="maximum transfer time in seconds",

    )
    receive.set_defaults(handler=command_receive)

    stop = commands.add_parser(

        "stop",
        help="stop the managed HarmonyOS guest",

    )
    stop.set_defaults(handler=command_stop)

    validate = commands.add_parser(

        "validate",
        help="validate a HarmonyOS device configuration",

    )
    validate.add_argument(

        "config",
        type=Path,
        help="path to the device JSON configuration",

    )
    validate.set_defaults(handler=command_validate)

    return parser


def main(arguments: Sequence[str] | None = None) -> int:

    parser = create_parser()
    parsed = parser.parse_args(arguments)
    handler = getattr(parsed, "handler", None)

    if handler is None:

        parser.print_help()

        return 0

    return handler(parsed)


if __name__ == "__main__":
    raise SystemExit(main())
