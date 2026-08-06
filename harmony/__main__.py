from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from harmony.config import DeviceConfigError, load_device_images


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


def create_parser() -> argparse.ArgumentParser:

    parser = argparse.ArgumentParser(

        prog="harmony",
        description="Prepare and run HarmonyOS with the project QEMU build.",

    )

    commands = parser.add_subparsers(dest="command")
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
