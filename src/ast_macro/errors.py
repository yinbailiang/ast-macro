"""Exception types for ast_macro."""


class MacroSyntaxError(SyntaxError):
    """A macro declaration uses unsupported syntax or is invalid."""


class MacroEvaluationError(RuntimeError):
    """Evaluation of declarative macro data failed during matching or expansion."""


class MacroRuntimeError(RuntimeError):
    """Raised when calling a macro function or compile-time context object at runtime."""


class MacroFuelExhausted(RuntimeError):
    """Macro expansion exceeded the fuel limit (possible infinite recursion)."""
