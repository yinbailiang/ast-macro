"""Macro expansion engine: lexical scopes, recursive expansion, and fuel limiting."""

import ast
from collections.abc import Callable, Iterator
from functools import wraps
from typing import Never, cast

from .errors import MacroFuelExhausted, MacroRuntimeError, MacroSyntaxError
from .spec import (
    MacroRule,
    compile_macro_function,
    is_macro_declaration,
    is_macro_decorator,
)
from .symbols import SymbolAnalysis, SymbolTable, analyze, unknown_symbols

DEFAULT_FUEL: int = 1000

_UNKNOWN_SYMBOLS = unknown_symbols()


def macro[F: Callable[..., ast.AST | None]](fn: F) -> F:
    """Marker-only decorator: replaces the macro function with a stub that raises when called.

    Macro declarations are only statically scanned and interpreted during preprocessing; the macro body never runs at runtime.
    """
    fn_name: str = getattr(fn, "__name__", "<macro>")

    @wraps(fn)
    def _macro_stub(*args: object, **kwargs: object) -> Never:
        raise MacroRuntimeError(
            f"Macro function {fn_name!r} can only be expanded during preprocessing and cannot be called at runtime"
        )

    return cast(F, _macro_stub)


def _declaration_error(
    message: str, node: ast.AST, filename: str
) -> MacroSyntaxError:
    lineno = getattr(node, "lineno", None)
    location = f"{filename}:{lineno}" if lineno is not None else filename
    return MacroSyntaxError(f"{location}: {message}")


class MacroTransformer(ast.NodeTransformer):
    """Scan ``@macro`` declarations and recursively expand macros by lexical scope until a fixed point or fuel exhaustion.

    - Scopes: Module / FunctionDef / AsyncFunctionDef / ClassDef each have a scope layer;
      inner scopes inherit and take precedence over outer scopes; within a scope, case order decides precedence; only code textually after a declaration is affected;
    - ``@macro`` function bodies are not transformed and are kept as-is (at runtime they are stubs that raise ``MacroRuntimeError``);
    - Each replacement consumes 1 unit of fuel; exhaustion raises ``MacroFuelExhausted``;
    - Post-order + recursion: children are processed first, then the current node; replacements are traversed again.
    """

    def __init__(self, *, fuel: int = DEFAULT_FUEL, filename: str = "<unknown>") -> None:
        if fuel < 0:
            raise ValueError("fuel must be >= 0")
        self.initial_fuel: int = fuel
        self.fuel: int = fuel
        self.filename: str = filename
        self._scopes: list[list[MacroRule]] = []
        self._depth: int = 0
        self._symbol_analysis: SymbolAnalysis | None = None

    def visit(self, node: ast.AST) -> ast.AST:
        self._depth += 1
        try:
            visited = super().visit(node)
            return self._rewrite(visited)
        except RecursionError as exc:
            if self._depth == 1:
                raise MacroFuelExhausted(
                    "Macro expansion nested too deeply; possible infinite recursion"
                ) from exc
            raise
        finally:
            self._depth -= 1

    def visit_Module(self, node: ast.Module) -> ast.Module:
        if self._symbol_analysis is None:
            self._symbol_analysis = analyze(node)
        node.body = self._visit_scope_body(node.body)
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        if is_macro_declaration(node):
            raise _declaration_error(
                "@macro functions must be direct statements of a module/function/class body", node, self.filename
            )
        return self._visit_scope_node(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        if is_macro_declaration(node):
            raise _declaration_error(
                "@macro functions must be direct statements of a module/function/class body", node, self.filename
            )
        return self._visit_scope_node(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        if any(is_macro_decorator(decorator) for decorator in node.decorator_list):
            raise _declaration_error("@macro can only decorate functions", node, self.filename)
        return self._visit_scope_node(node)

    def _visit_scope_node[
        T: (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    ](self, node: T) -> T:
        body = node.body
        node.body = []
        try:
            self.generic_visit(node)
        finally:
            node.body = body
        node.body = self._visit_scope_body(body)
        return node

    def _visit_scope_body(self, body: list[ast.stmt]) -> list[ast.stmt]:
        scope: list[MacroRule] = []
        self._scopes.append(scope)
        try:
            new_body: list[ast.stmt] = []
            for stmt in body:
                if is_macro_declaration(stmt):
                    assert isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
                    scope.extend(compile_macro_function(stmt, self.filename))
                    new_body.append(stmt)
                    continue
                new_body.append(cast(ast.stmt, self.visit(stmt)))
            return new_body
        finally:
            self._scopes.pop()

    def _iter_rules(self) -> Iterator[MacroRule]:
        for scope in reversed(self._scopes):
            yield from scope

    def _symbols_for(self, node: ast.AST) -> SymbolTable:
        if self._symbol_analysis is None:
            return _UNKNOWN_SYMBOLS
        return self._symbol_analysis.scope_for(node)

    def _rewrite(self, node: ast.AST) -> ast.AST:
        while True:
            symbols = self._symbols_for(node)
            for rule in self._iter_rules():
                env = rule.match(node, symbols)
                if env is None:
                    continue
                replacement = rule.expand(env, symbols)
                if replacement is node:
                    return node
                self._consume_fuel()
                node = ast.copy_location(replacement, node)
                node = cast(ast.AST, super().visit(node))
                break
            else:
                return node

    def _consume_fuel(self) -> None:
        if self.fuel <= 0:
            raise MacroFuelExhausted(
                f"Macro expansion exceeded the fuel limit of {self.initial_fuel}; possible infinite recursion"
            )
        self.fuel -= 1
