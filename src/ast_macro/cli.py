"""Command-line entry point: run or translate Python scripts with ast_macro."""

import argparse
import os
import sys

from .engine import DEFAULT_FUEL
from .preprocessor import preprocess_path, run_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ast-macro",
        description=(
            "Run a Python script with ast_macro macro expansion, "
            "or translate it to expanded source"
        ),
    )
    parser.add_argument("script", help="Path to the script to run or translate")
    parser.add_argument(
        "script_args",
        nargs=argparse.REMAINDER,
        help="Arguments passed to the script",
    )
    parser.add_argument(
        "--fuel",
        type=int,
        default=DEFAULT_FUEL,
        help=f"Maximum number of macro expansions (default {DEFAULT_FUEL})",
    )
    parser.add_argument(
        "--translate",
        "-t",
        action="store_true",
        help="Emit expanded Python source instead of executing the script",
    )
    parser.add_argument(
        "--output",
        "-o",
        metavar="FILE",
        help="Write translated source to FILE (only valid with --translate)",
    )
    args = parser.parse_args(argv)

    script = args.script
    if not os.path.isfile(script):
        parser.error(f"Script not found: {script}")
    if args.output is not None and not args.translate:
        parser.error("--output can only be used with --translate")
    if args.translate:
        if args.script_args:
            parser.error("Cannot pass script arguments together with --translate")
        translated = preprocess_path(script, fuel=args.fuel)
        if args.output is None:
            sys.stdout.write(translated)
        else:
            with open(args.output, "w", encoding="utf-8", newline="\n") as f:
                f.write(translated)
        return 0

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
