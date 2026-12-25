"""Command-line entry point: ``ast-macro script.py [args...]``."""

import argparse
import os
import sys

from .engine import DEFAULT_FUEL
from .preprocessor import run_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ast-macro",
        description="Expand macros with the ast_macro preprocessor and run a Python script",
    )
    parser.add_argument("script", help="Path to the script to run")
    parser.add_argument("script_args", nargs=argparse.REMAINDER, help="Arguments passed to the script")
    parser.add_argument(
        "--fuel",
        type=int,
        default=DEFAULT_FUEL,
        help=f"Maximum number of macro expansions (default {DEFAULT_FUEL})",
    )
    args = parser.parse_args(argv)

    script = args.script
    if not os.path.isfile(script):
        parser.error(f"Script not found: {script}")

    script_dir = os.path.dirname(os.path.abspath(script))
    sys.path.insert(0, script_dir)
    old_argv = sys.argv
    sys.argv = [script, *args.script_args]
    try:
        run_path(script, fuel=args.fuel)
    finally:
        sys.argv = old_argv
        try:
            sys.path.remove(script_dir)
        except ValueError:
            pass
    return 0
