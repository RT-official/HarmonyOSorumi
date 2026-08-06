from __future__ import annotations

import argparse
from collections.abc import Sequence


def create_parser() -> argparse.ArgumentParser:

    return argparse.ArgumentParser(

        prog="harmony",
        description="Prepare and run HarmonyOS with the project QEMU build.",

    )


def main(arguments: Sequence[str] | None = None) -> int:

    parser = create_parser()
    parser.parse_args(arguments)
    parser.print_help()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
