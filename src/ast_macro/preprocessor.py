"""Preprocessor: parse source, statically expand declarative macros, then compile/run or emit source."""

import ast
import os
import tokenize
from typing import Any, cast

from .engine import DEFAULT_FUEL, MacroTransformer


def run_code(
    source: str,
    filename: str = "<string>",
    namespace: dict[str, Any] | None = None,
    *,
    fuel: int = DEFAULT_FUEL,
) -> dict[str, Any]:
    """Parse the source, statically expand macros, then compile and execute it."""
    tree = ast.parse(source, filename)
    transformed = cast(
        ast.Module,
        MacroTransformer(fuel=fuel, filename=filename).visit(tree),
    )
    ast.fix_missing_locations(transformed)
    ns: dict[str, Any] = {} if namespace is None else namespace
    ns.setdefault("__name__", "__main__")
    ns.setdefault("__file__", filename)
    ns.setdefault("__package__", None)
    ns.setdefault("__spec__", None)
    exec(compile(transformed, filename, "exec", dont_inherit=True), ns)
    return ns


def run_path(
    path: str | os.PathLike[str],
    namespace: dict[str, Any] | None = None,
    *,
    fuel: int = DEFAULT_FUEL,
) -> dict[str, Any]:
    """Read a file (respecting PEP 263 encoding declarations), preprocess it, and execute it."""
    filename = os.fspath(path)
    with tokenize.open(filename) as f:
        source = f.read()
    return run_code(source, filename=filename, namespace=namespace, fuel=fuel)


def preprocess_source(
    source: str,
    filename: str = "<string>",
    *,
    fuel: int = DEFAULT_FUEL,
) -> str:
    """Statically expand macros in the source and return the transformed source string.

    Pure static transformation: no user code is executed (``@macro`` function declarations
    are kept as-is; at runtime the decorator replaces them with error-raising stubs).
    """
    tree = ast.parse(source, filename)
    transformed = cast(
        ast.Module,
        MacroTransformer(fuel=fuel, filename=filename).visit(tree),
    )
    ast.fix_missing_locations(transformed)
    return ast.unparse(transformed) + "\n"


def preprocess_path(
    path: str | os.PathLike[str],
    *,
    fuel: int = DEFAULT_FUEL,
) -> str:
    """Read a file (respecting PEP 263 encoding declarations) and statically expand its macros."""
    filename = os.fspath(path)
    with tokenize.open(filename) as f:
        source = f.read()
    return preprocess_source(source, filename=filename, fuel=fuel)
