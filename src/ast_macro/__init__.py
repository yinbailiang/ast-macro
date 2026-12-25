"""ast_macro: declarative AST macro preprocessor (statically scans ``@macro``; never executes user code)."""

from .cli import main
from .engine import DEFAULT_FUEL, MacroTransformer, macro
from .errors import (
    MacroEvaluationError,
    MacroFuelExhausted,
    MacroRuntimeError,
    MacroSyntaxError,
)
from .preprocessor import preprocess_path, preprocess_source, run_code, run_path
from .symbols import NameKind, SymbolTable

__all__ = [
    "DEFAULT_FUEL",
    "MacroEvaluationError",
    "MacroFuelExhausted",
    "MacroRuntimeError",
    "MacroSyntaxError",
    "MacroTransformer",
    "NameKind",
    "SymbolTable",
    "macro",
    "main",
    "preprocess_path",
    "preprocess_source",
    "run_code",
    "run_path",
]
