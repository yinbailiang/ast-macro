"""Static lexical scope analysis and SymbolTable context implementation (no user code execution)."""

import ast
from typing import Literal

from .errors import MacroRuntimeError

type NameKind = Literal[
    "global",
    "local",
    "free",
    "class",
    "comprehension",
    "parameter",
    "unknown",
]
type _ScopeKind = Literal["module", "function", "lambda", "class", "comprehension"]


class SymbolTable:
    """Read-only symbol information for the current scope (only usable from the live object injected by the preprocessor).

    The public type is only a compile-time context marker: at runtime macro functions are
    replaced with stubs raising ``MacroRuntimeError``, so instantiating this class and calling
    its methods has no runtime semantics.
    """

    __slots__ = ()

    def is_global(self, name: str) -> bool:
        raise MacroRuntimeError(
            "SymbolTable is only injected by the preprocessor during preprocessing and cannot be used at runtime"
        )

    def kind_of(self, name: str) -> NameKind:
        raise MacroRuntimeError(
            "SymbolTable is only injected by the preprocessor during preprocessing and cannot be used at runtime"
        )


class _LiveSymbols(SymbolTable):
    __slots__ = ("_scope",)

    def __init__(self, scope: "_Scope") -> None:
        self._scope = scope

    def is_global(self, name: str) -> bool:
        return self._scope.kind_of(name) == "global"

    def kind_of(self, name: str) -> NameKind:
        return self._scope.kind_of(name)


class _Scope:
    __slots__ = (
        "kind",
        "parent",
        "raw_locals",
        "parameters",
        "global_decls",
        "nonlocal_decls",
        "locals",
        "_symbols",
    )

    def __init__(self, kind: _ScopeKind, parent: "_Scope | None") -> None:
        self.kind: _ScopeKind = kind
        self.parent: _Scope | None = parent
        self.raw_locals: set[str] = set()
        self.parameters: set[str] = set()
        self.global_decls: set[str] = set()
        self.nonlocal_decls: set[str] = set()
        self.locals: set[str] = set()
        self._symbols: _LiveSymbols | None = None

    def finalize(self) -> None:
        self.locals = self.raw_locals - self.global_decls - self.nonlocal_decls

    @property
    def symbols(self) -> SymbolTable:
        if self._symbols is None:
            self._symbols = _LiveSymbols(self)
        return self._symbols

    def kind_of(self, name: str) -> NameKind:
        scope: _Scope | None = self
        direct = True
        saw_nonlocal = False
        while scope is not None:
            if name in scope.global_decls:
                return "global"
            if name in scope.nonlocal_decls:
                saw_nonlocal = True
            if scope.kind == "module":
                return "unknown" if saw_nonlocal else "global"
            if scope.kind == "class":
                if name in scope.locals:
                    return "class" if direct else "free"
                parent = scope.parent
                while parent is not None and parent.kind == "class":
                    parent = parent.parent
                scope = parent
                direct = False
                continue
            if name in scope.parameters:
                return "parameter" if direct else "free"
            if name in scope.locals:
                if direct:
                    return (
                        "comprehension" if scope.kind == "comprehension" else "local"
                    )
                return "free"
            parent = scope.parent
            while parent is not None and parent.kind == "class":
                parent = parent.parent
            scope = parent
            direct = False
        return "unknown"


class _UnknownSymbols(SymbolTable):
    __slots__ = ()

    def is_global(self, name: str) -> bool:
        return False

    def kind_of(self, name: str) -> NameKind:
        return "unknown"


_UNKNOWN_SYMBOLS = _UnknownSymbols()


def unknown_symbols() -> SymbolTable:
    """Conservative empty symbol table used internally when no scope context exists."""
    return _UNKNOWN_SYMBOLS


class SymbolAnalysis:
    __slots__ = ("_scopes",)

    def __init__(self, scopes: dict[int, _Scope]) -> None:
        self._scopes = scopes

    def scope_for(self, node: ast.AST) -> SymbolTable:
        scope = self._scopes.get(id(node))
        if scope is None:
            return _UNKNOWN_SYMBOLS
        return scope.symbols


def analyze(tree: ast.Module) -> SymbolAnalysis:
    """Statically analyze scopes in the whole module AST and return a node-to-symbol-table mapping."""
    return _Analyzer().analyze(tree)


class _Analyzer:
    __slots__ = ("_node_scopes", "_all_scopes")

    def __init__(self) -> None:
        self._node_scopes: dict[int, _Scope] = {}
        self._all_scopes: list[_Scope] = []

    def analyze(self, tree: ast.Module) -> SymbolAnalysis:
        module = self._new_scope("module", None)
        self._record(tree, module)
        self._visit_body(tree.body, module)
        for scope in self._all_scopes:
            scope.finalize()
        return SymbolAnalysis(self._node_scopes)

    def _record(self, node: ast.AST, scope: _Scope) -> None:
        self._node_scopes[id(node)] = scope

    def _new_scope(self, kind: _ScopeKind, parent: _Scope | None) -> _Scope:
        scope = _Scope(kind, parent)
        self._all_scopes.append(scope)
        return scope

    def _visit_body(self, body: list[ast.stmt], scope: _Scope) -> None:
        for stmt in body:
            self._visit_stmt(stmt, scope)

    def _visit_any(self, node: ast.AST, scope: _Scope) -> None:
        if isinstance(node, ast.stmt):
            self._visit_stmt(node, scope)
            return
        if isinstance(node, ast.expr):
            self._visit_expr(node, scope)
            return
        self._record(node, scope)
        for child in ast.iter_child_nodes(node):
            self._visit_any(child, scope)

    def _collect_target(self, target: ast.expr, scope: _Scope) -> None:
        self._record(target, scope)
        if isinstance(target, ast.Name):
            scope.raw_locals.add(target.id)
            return
        if isinstance(target, ast.Starred):
            self._collect_target(target.value, scope)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self._collect_target(element, scope)
            return
        self._visit_expr(target, scope)

    def _visit_stmt(self, stmt: ast.stmt, scope: _Scope) -> None:
        self._record(stmt, scope)
        match stmt:
            case ast.FunctionDef():
                self._visit_function(stmt, scope)
            case ast.AsyncFunctionDef():
                self._visit_function(stmt, scope)
            case ast.ClassDef():
                self._visit_class(stmt, scope)
            case ast.Import(names=aliases):
                for alias in aliases:
                    bound = (
                        alias.asname
                        if alias.asname is not None
                        else alias.name.split(".")[0]
                    )
                    scope.raw_locals.add(bound)
            case ast.ImportFrom(names=aliases):
                for alias in aliases:
                    bound = alias.asname if alias.asname is not None else alias.name
                    scope.raw_locals.add(bound)
            case ast.Global(names=names):
                scope.global_decls.update(names)
            case ast.Nonlocal(names=names):
                scope.nonlocal_decls.update(names)
            case ast.Assign(targets=targets, value=value):
                self._visit_expr(value, scope)
                for target in targets:
                    self._collect_target(target, scope)
            case ast.AnnAssign(target=target, annotation=annotation, value=value):
                self._collect_target(target, scope)
                self._visit_expr(annotation, scope)
                if value is not None:
                    self._visit_expr(value, scope)
            case ast.AugAssign(target=target, value=value):
                self._collect_target(target, scope)
                self._visit_expr(value, scope)
            case ast.For():
                self._visit_for(stmt, scope)
            case ast.AsyncFor():
                self._visit_for(stmt, scope)
            case ast.With():
                self._visit_with(stmt, scope)
            case ast.AsyncWith():
                self._visit_with(stmt, scope)
            case ast.If(test=test, body=body, orelse=orelse):
                self._visit_expr(test, scope)
                self._visit_body(body, scope)
                self._visit_body(orelse, scope)
            case ast.While(test=test, body=body, orelse=orelse):
                self._visit_expr(test, scope)
                self._visit_body(body, scope)
                self._visit_body(orelse, scope)
            case ast.Try():
                self._visit_try(stmt, scope)
            case ast.TryStar():
                self._visit_try(stmt, scope)
            case ast.Match(subject=subject, cases=cases):
                self._visit_expr(subject, scope)
                for case in cases:
                    self._record(case, scope)
                    if case.guard is not None:
                        self._visit_expr(case.guard, scope)
                    self._visit_pattern(case.pattern, scope)
                    self._visit_body(case.body, scope)
            case ast.Delete(targets=targets):
                for target in targets:
                    self._collect_target(target, scope)
            case ast.Expr(value=value):
                self._visit_expr(value, scope)
            case ast.Return(value=value):
                if value is not None:
                    self._visit_expr(value, scope)
            case ast.Raise(exc=exc, cause=cause):
                if exc is not None:
                    self._visit_expr(exc, scope)
                if cause is not None:
                    self._visit_expr(cause, scope)
            case ast.Assert(test=test, msg=msg):
                self._visit_expr(test, scope)
                if msg is not None:
                    self._visit_expr(msg, scope)
            case ast.TypeAlias():
                self._visit_type_alias(stmt, scope)
            case _:
                for child in ast.iter_child_nodes(stmt):
                    self._visit_any(child, scope)

    def _visit_for(self, node: ast.For | ast.AsyncFor, scope: _Scope) -> None:
        self._record(node, scope)
        self._visit_expr(node.iter, scope)
        self._collect_target(node.target, scope)
        self._visit_body(node.body, scope)
        self._visit_body(node.orelse, scope)

    def _visit_with(self, node: ast.With | ast.AsyncWith, scope: _Scope) -> None:
        self._record(node, scope)
        for item in node.items:
            self._record(item, scope)
            self._visit_expr(item.context_expr, scope)
            if item.optional_vars is not None:
                self._collect_target(item.optional_vars, scope)
        self._visit_body(node.body, scope)

    def _visit_try(self, node: ast.Try | ast.TryStar, scope: _Scope) -> None:
        self._record(node, scope)
        self._visit_body(node.body, scope)
        for handler in node.handlers:
            self._record(handler, scope)
            if handler.type is not None:
                self._visit_expr(handler.type, scope)
            if handler.name is not None:
                scope.raw_locals.add(handler.name)
            self._visit_body(handler.body, scope)
        self._visit_body(node.orelse, scope)
        self._visit_body(node.finalbody, scope)

    def _visit_type_alias(self, node: ast.TypeAlias, scope: _Scope) -> None:
        self._record(node, scope)
        self._record(node.name, scope)
        scope.raw_locals.add(node.name.id)
        self._visit_expr(node.value, scope)

    def _visit_function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef, outer: _Scope
    ) -> None:
        self._record(node, outer)
        outer.raw_locals.add(node.name)
        for decorator in node.decorator_list:
            self._visit_expr(decorator, outer)
        function_scope = self._new_scope("function", outer)
        arguments = node.args
        all_args: list[ast.arg] = [*arguments.posonlyargs, *arguments.args]
        if arguments.vararg is not None:
            all_args.append(arguments.vararg)
        all_args.extend(arguments.kwonlyargs)
        if arguments.kwarg is not None:
            all_args.append(arguments.kwarg)
        for arg in all_args:
            self._record(arg, outer)
            function_scope.parameters.add(arg.arg)
            if arg.annotation is not None:
                self._visit_expr(arg.annotation, outer)
        for default in arguments.defaults:
            self._visit_expr(default, outer)
        for default in arguments.kw_defaults:
            if default is not None:
                self._visit_expr(default, outer)
        if node.returns is not None:
            self._visit_expr(node.returns, outer)
        self._visit_body(node.body, function_scope)

    def _visit_class(self, node: ast.ClassDef, outer: _Scope) -> None:
        self._record(node, outer)
        outer.raw_locals.add(node.name)
        for decorator in node.decorator_list:
            self._visit_expr(decorator, outer)
        for base in node.bases:
            self._visit_expr(base, outer)
        for keyword in node.keywords:
            self._visit_expr(keyword.value, outer)
        class_scope = self._new_scope("class", outer)
        self._visit_body(node.body, class_scope)

    def _visit_lambda(self, node: ast.Lambda, outer: _Scope) -> None:
        lambda_scope = self._new_scope("lambda", outer)
        arguments = node.args
        all_args: list[ast.arg] = [*arguments.posonlyargs, *arguments.args]
        if arguments.vararg is not None:
            all_args.append(arguments.vararg)
        all_args.extend(arguments.kwonlyargs)
        if arguments.kwarg is not None:
            all_args.append(arguments.kwarg)
        for arg in all_args:
            self._record(arg, outer)
            lambda_scope.parameters.add(arg.arg)
            if arg.annotation is not None:
                self._visit_expr(arg.annotation, outer)
        for default in arguments.defaults:
            self._visit_expr(default, outer)
        for default in arguments.kw_defaults:
            if default is not None:
                self._visit_expr(default, outer)
        self._visit_expr(node.body, lambda_scope)

    def _visit_expr(self, expr: ast.expr, scope: _Scope) -> None:
        self._record(expr, scope)
        if isinstance(expr, ast.Lambda):
            self._visit_lambda(expr, scope)
            return
        if isinstance(
            expr, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
        ):
            self._visit_comprehension(expr, scope)
            return
        if isinstance(expr, ast.NamedExpr):
            self._visit_expr(expr.value, scope)
            target_scope = scope
            while (
                target_scope.kind == "comprehension"
                and target_scope.parent is not None
            ):
                target_scope = target_scope.parent
            self._collect_target(expr.target, target_scope)
            return
        if isinstance(expr, (ast.Name, ast.Constant)):
            return
        for child in ast.iter_child_nodes(expr):
            self._visit_any(child, scope)

    def _visit_comprehension(
        self,
        node: ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp,
        outer: _Scope,
    ) -> None:
        generators = node.generators
        if not generators:
            return
        first = generators[0]
        self._visit_expr(first.iter, outer)
        comp_scope = self._new_scope("comprehension", outer)
        for generator in generators:
            self._record(generator, comp_scope)
            if generator is not first:
                self._visit_expr(generator.iter, comp_scope)
            self._collect_target(generator.target, comp_scope)
            for condition in generator.ifs:
                self._visit_expr(condition, comp_scope)
        if isinstance(node, ast.DictComp):
            self._visit_expr(node.key, comp_scope)
            if node.value is not None:
                self._visit_expr(node.value, comp_scope)
        else:
            self._visit_expr(node.elt, comp_scope)

    def _visit_pattern(self, pattern: ast.pattern, scope: _Scope) -> None:
        self._record(pattern, scope)
        if isinstance(pattern, ast.MatchValue):
            self._visit_expr(pattern.value, scope)
            return
        if isinstance(pattern, ast.MatchSingleton):
            return
        if isinstance(pattern, ast.MatchSequence):
            for subpattern in pattern.patterns:
                self._visit_pattern(subpattern, scope)
            return
        if isinstance(pattern, ast.MatchMapping):
            for key in pattern.keys:
                self._visit_expr(key, scope)
            for subpattern in pattern.patterns:
                self._visit_pattern(subpattern, scope)
            if pattern.rest is not None:
                scope.raw_locals.add(pattern.rest)
            return
        if isinstance(pattern, ast.MatchClass):
            self._visit_expr(pattern.cls, scope)
            for subpattern in pattern.patterns:
                self._visit_pattern(subpattern, scope)
            for subpattern in pattern.kwd_patterns:
                self._visit_pattern(subpattern, scope)
            return
        if isinstance(pattern, ast.MatchStar):
            if pattern.name is not None:
                scope.raw_locals.add(pattern.name)
            return
        if isinstance(pattern, ast.MatchAs):
            if pattern.pattern is not None:
                self._visit_pattern(pattern.pattern, scope)
            if pattern.name is not None:
                scope.raw_locals.add(pattern.name)
            return
        if isinstance(pattern, ast.MatchOr):
            for subpattern in pattern.patterns:
                self._visit_pattern(subpattern, scope)
