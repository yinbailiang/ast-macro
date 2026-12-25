"""Static parsing, validation, and execution model for declarative macro definitions.

The preprocessor only interprets the whitelisted syntax subset defined here and never executes user code.
"""

import ast
import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from .errors import MacroEvaluationError, MacroSyntaxError
from .symbols import SymbolTable

_MACRO_MODULE = "ast_macro"
_MACRO_NAME = "macro"
_MISSING = object()


def _error(message: str, node: ast.AST, filename: str) -> MacroSyntaxError:
    lineno = getattr(node, "lineno", None)
    offset = getattr(node, "col_offset", None)
    location = f"{filename}:{lineno}" if lineno is not None else filename
    if offset is not None:
        location = f"{location}:{offset + 1}"
    return MacroSyntaxError(f"{location}: {message}")


def is_macro_decorator(decorator: ast.expr) -> bool:
    """Return whether an expression is the ``macro`` / ``ast_macro.macro`` decorator marker."""
    if isinstance(decorator, ast.Name):
        return decorator.id == _MACRO_NAME
    return (
        isinstance(decorator, ast.Attribute)
        and decorator.attr == _MACRO_NAME
        and isinstance(decorator.value, ast.Name)
        and decorator.value.id == _MACRO_MODULE
    )


def is_macro_declaration(stmt: ast.stmt) -> bool:
    """Return whether a statement is a function declaration decorated with ``@macro`` (sync or async)."""
    return isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
        is_macro_decorator(decorator) for decorator in stmt.decorator_list
    )


class _Pattern:
    __slots__ = ()


@dataclass(frozen=True, slots=True)
class _PWildcard(_Pattern):
    pass


@dataclass(frozen=True, slots=True)
class _PCapture(_Pattern):
    name: str


@dataclass(frozen=True, slots=True)
class _PLiteral(_Pattern):
    value: object


@dataclass(frozen=True, slots=True)
class _PStar(_Pattern):
    name: str | None


@dataclass(frozen=True, slots=True)
class _PSequence(_Pattern):
    parts: tuple[_Pattern, ...]


@dataclass(frozen=True, slots=True)
class _PClass(_Pattern):
    node_type: type[ast.AST]
    fields: tuple[tuple[str, _Pattern], ...]


@dataclass(frozen=True, slots=True)
class _POr(_Pattern):
    options: tuple[_Pattern, ...]


@dataclass(frozen=True, slots=True)
class _PAs(_Pattern):
    pattern: _Pattern
    name: str


class _Expr:
    __slots__ = ()


@dataclass(frozen=True, slots=True)
class _EConst(_Expr):
    value: object


@dataclass(frozen=True, slots=True)
class _EName(_Expr):
    name: str


@dataclass(frozen=True, slots=True)
class _EAttr(_Expr):
    value: _Expr
    attr: str


@dataclass(frozen=True, slots=True)
class _ESlice(_Expr):
    lower: _Expr | None
    upper: _Expr | None
    step: _Expr | None


@dataclass(frozen=True, slots=True)
class _ESubscript(_Expr):
    value: _Expr
    key: _Expr


@dataclass(frozen=True, slots=True)
class _EUnary(_Expr):
    op: ast.unaryop
    operand: _Expr


@dataclass(frozen=True, slots=True)
class _EBool(_Expr):
    op: ast.boolop
    values: tuple[_Expr, ...]


@dataclass(frozen=True, slots=True)
class _EBin(_Expr):
    op: ast.operator
    left: _Expr
    right: _Expr


@dataclass(frozen=True, slots=True)
class _ECompare(_Expr):
    left: _Expr
    ops: tuple[ast.cmpop, ...]
    comparators: tuple[_Expr, ...]


@dataclass(frozen=True, slots=True)
class _EIfExp(_Expr):
    test: _Expr
    body: _Expr
    orelse: _Expr


@dataclass(frozen=True, slots=True)
class _EList(_Expr):
    items: tuple[_Expr, ...]


@dataclass(frozen=True, slots=True)
class _ETuple(_Expr):
    items: tuple[_Expr, ...]


@dataclass(frozen=True, slots=True)
class _ELen(_Expr):
    arg: _Expr


@dataclass(frozen=True, slots=True)
class _EIsInstance(_Expr):
    value: _Expr
    types: tuple[type[object], ...]


@dataclass(frozen=True, slots=True)
class _ESymbolsCall(_Expr):
    method: str
    arg: _Expr


class _TemplateSpec:
    __slots__ = ()


@dataclass(frozen=True, slots=True)
class _TNode(_TemplateSpec):
    node_type: type[ast.AST]
    fields: tuple[tuple[str, object], ...]


@dataclass(frozen=True, slots=True)
class _TCapture(_TemplateSpec):
    name: str


@dataclass(frozen=True, slots=True)
class _TComputed(_TemplateSpec):
    expr: _Expr


@dataclass(frozen=True, slots=True)
class _TList(_TemplateSpec):
    items: tuple[object, ...]


@dataclass(frozen=True, slots=True)
class _TTuple(_TemplateSpec):
    items: tuple[object, ...]


def _as_sequence(value: object) -> list[object] | None:
    """Normalize list/tuple to list[object] to avoid leaking Unknown types."""
    if isinstance(value, list):
        return cast(list[object], value)
    if isinstance(value, tuple):
        return list(cast(tuple[object, ...], value))
    return None


def _sequence_length(value: object) -> int | None:
    if isinstance(value, str) or isinstance(value, bytes):
        return len(value)
    sequence = _as_sequence(value)
    return None if sequence is None else len(sequence)


def _resolve_ast_class(expr: ast.expr, filename: str) -> type[ast.AST]:
    """Statically resolve ``ast.X`` to a stdlib ast node class without executing user code."""
    if (
        isinstance(expr, ast.Attribute)
        and isinstance(expr.value, ast.Name)
        and expr.value.id == "ast"
    ):
        candidate = getattr(ast, expr.attr, None)
        if isinstance(candidate, type) and issubclass(candidate, ast.AST):
            return candidate
    raise _error("Types must be written as ast.<AST node class>", expr, filename)


def _literal_value(expr: ast.expr, filename: str) -> object:
    if isinstance(expr, ast.Constant):
        value = expr.value
        if (
            value is None
            or value is Ellipsis
            or isinstance(value, (bool, int, float, complex, str, bytes))
        ):
            return value
        raise _error("Unsupported constant literal", expr, filename)
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, (ast.USub, ast.UAdd)):
        inner = _literal_value(expr.operand, filename)
        if isinstance(inner, (int, float, complex)) and not isinstance(inner, bool):
            return -inner if isinstance(expr.op, ast.USub) else +inner
    raise _error("Pattern literals must be Python constants", expr, filename)


def _merge_names(
    base: frozenset[str], extra: frozenset[str], node: ast.AST, filename: str
) -> frozenset[str]:
    duplicates = base & extra
    if duplicates:
        joined = ", ".join(sorted(duplicates))
        raise _error(f"Duplicate capture name in pattern: {joined}", node, filename)
    return base | extra


def _compile_pattern(
    pattern: ast.pattern, filename: str
) -> tuple[_Pattern, frozenset[str]]:
    """Statically compile a Python match pattern into an internal pattern object and collect capture names."""
    match pattern:
        case ast.MatchSingleton(value=value):
            if value not in (None, True, False):
                raise _error("Unsupported singleton literal", pattern, filename)
            return _PLiteral(value), frozenset()
        case ast.MatchValue(value=expr):
            return _PLiteral(_literal_value(expr, filename)), frozenset()
        case ast.MatchAs(pattern=None, name=None):
            return _PWildcard(), frozenset()
        case ast.MatchAs(pattern=None, name=name):
            assert name is not None
            return _PCapture(name), frozenset({name})
        case ast.MatchAs(pattern=inner, name=name):
            assert inner is not None
            compiled, names = _compile_pattern(inner, filename)
            if name is None:
                return compiled, names
            if name in names:
                raise _error(f"Duplicate capture name in pattern: {name}", pattern, filename)
            return _PAs(compiled, name), names | frozenset({name})
        case ast.MatchOr(patterns=options):
            if not options:
                raise _error("Or-pattern cannot be empty", pattern, filename)
            compiled_options: list[_Pattern] = []
            option_names: frozenset[str] | None = None
            for option in options:
                compiled, names = _compile_pattern(option, filename)
                if option_names is None:
                    option_names = names
                elif names != option_names:
                    raise _error("All branches of an or-pattern must capture the same variables", option, filename)
                compiled_options.append(compiled)
            if option_names is None:
                raise _error("Or-pattern cannot be empty", pattern, filename)
            return _POr(tuple(compiled_options)), option_names
        case ast.MatchSequence(patterns=parts):
            compiled_parts: list[_Pattern] = []
            names: frozenset[str] = frozenset()
            star_count = 0
            for part in parts:
                if isinstance(part, ast.MatchStar):
                    star_count += 1
                    if star_count > 1:
                        raise _error("A sequence pattern may contain at most one * capture", part, filename)
                    if part.name is None:
                        compiled_star = _PStar(None)
                        part_names: frozenset[str] = frozenset()
                    else:
                        compiled_star = _PStar(part.name)
                        part_names = frozenset({part.name})
                    names = _merge_names(names, part_names, part, filename)
                    compiled_parts.append(compiled_star)
                    continue
                compiled, part_names = _compile_pattern(part, filename)
                names = _merge_names(names, part_names, part, filename)
                compiled_parts.append(compiled)
            return _PSequence(tuple(compiled_parts)), names
        case ast.MatchClass(
            cls=cls_expr,
            patterns=positional,
            kwd_attrs=attrs,
            kwd_patterns=kwd_patterns,
        ):
            if positional:
                raise _error("Class patterns on ast nodes only support keyword fields (e.g. func=...)", pattern, filename)
            node_type = _resolve_ast_class(cls_expr, filename)
            valid_fields = node_type._fields
            compiled_fields: list[tuple[str, _Pattern]] = []
            names: frozenset[str] = frozenset()
            for attr, subpattern in zip(attrs, kwd_patterns, strict=True):
                if attr not in valid_fields:
                    raise _error(
                        f"{node_type.__name__} has no matchable field {attr!r}",
                        subpattern,
                        filename,
                    )
                compiled, sub_names = _compile_pattern(subpattern, filename)
                names = _merge_names(names, sub_names, subpattern, filename)
                compiled_fields.append((attr, compiled))
            return _PClass(node_type, tuple(compiled_fields)), names
        case ast.MatchMapping():
            raise _error("Mapping patterns are not supported", pattern, filename)
        case ast.MatchStar():
            raise _error("* captures are only allowed in sequence patterns", pattern, filename)
        case _:
            raise _error(f"Unsupported pattern: {type(pattern).__name__}", pattern, filename)


def _match_pattern(
    pattern: _Pattern, value: object, captures: dict[str, object]
) -> bool:
    """Match a value against a compiled pattern; on success write captures into captures."""
    match pattern:
        case _PWildcard():
            return True
        case _PCapture(name=name):
            captures[name] = value
            return True
        case _PLiteral(value=expected):
            return type(value) is type(expected) and bool(value == expected)
        case _PClass(node_type=node_type, fields=fields):
            if not isinstance(value, node_type):
                return False
            for field_name, subpattern in fields:
                if not hasattr(value, field_name):
                    return False
                if not _match_pattern(subpattern, getattr(value, field_name), captures):
                    return False
            return True
        case _PSequence(parts=parts):
            sequence = _as_sequence(value)
            if sequence is None:
                return False
            star_index = next(
                (i for i, part in enumerate(parts) if isinstance(part, _PStar)),
                None,
            )
            if star_index is None:
                if len(sequence) != len(parts):
                    return False
                return all(
                    _match_pattern(part, item, captures)
                    for part, item in zip(parts, sequence, strict=True)
                )
            before = parts[:star_index]
            after = parts[star_index + 1 :]
            if len(sequence) < len(before) + len(after):
                return False
            for part, item in zip(before, sequence[: len(before)], strict=True):
                if not _match_pattern(part, item, captures):
                    return False
            after_start = len(sequence) - len(after)
            for part, item in zip(after, sequence[after_start:], strict=True):
                if not _match_pattern(part, item, captures):
                    return False
            star = parts[star_index]
            assert isinstance(star, _PStar)
            if star.name is not None:
                captures[star.name] = sequence[len(before) : after_start]
            return True
        case _POr(options=options):
            for option in options:
                trial = dict(captures)
                if _match_pattern(option, value, trial):
                    captures.clear()
                    captures.update(trial)
                    return True
            return False
        case _PAs(pattern=inner, name=name):
            if not _match_pattern(inner, value, captures):
                return False
            captures[name] = value
            return True
        case _PStar():
            return False
        case _:
            return False


_SYMBOLS_METHODS: frozenset[str] = frozenset({"is_global", "kind_of"})

_BUILTIN_TYPES: dict[str, type[object]] = {
    "int": int,
    "float": float,
    "str": str,
    "bytes": bytes,
    "bool": bool,
    "list": list,
    "tuple": tuple,
}

_ARITHMETIC_OPS: tuple[type[ast.operator], ...] = (
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.FloorDiv,
    ast.Mod,
)

_COMPARE_OPS: tuple[type[ast.cmpop], ...] = (
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
)


def _compile_isinstance_type(expr: ast.expr, filename: str) -> type[object]:
    if isinstance(expr, ast.Name) and expr.id in _BUILTIN_TYPES:
        return _BUILTIN_TYPES[expr.id]
    return cast(type[object], _resolve_ast_class(expr, filename))


def _compile_isinstance_types(
    expr: ast.expr, filename: str
) -> tuple[type[object], ...]:
    if isinstance(expr, ast.Tuple):
        if not expr.elts:
            raise _error("isinstance type list cannot be empty", expr, filename)
        return tuple(_compile_isinstance_type(item, filename) for item in expr.elts)
    return (_compile_isinstance_type(expr, filename),)


def _compile_expr(
    expr: ast.expr,
    names: frozenset[str],
    filename: str,
    *,
    allow_symbols: bool = False,
) -> _Expr:
    """Compile an allowed pure expression from guards/templates into a safe internal evaluation tree."""

    def sub(item: ast.expr) -> _Expr:
        return _compile_expr(item, names, filename, allow_symbols=allow_symbols)

    match expr:
        case ast.Constant(value=value):
            if (
                value is None
                or value is Ellipsis
                or isinstance(value, (bool, int, float, complex, str, bytes))
            ):
                return _EConst(value)
            raise _error("Unsupported constant", expr, filename)
        case ast.Name(id="symbols"):
            if allow_symbols:
                raise _error(
                    "symbols may only be used to call whitelisted SymbolTable methods", expr, filename
                )
            raise _error("Unknown name 'symbols' (macro function does not declare a symbols parameter)", expr, filename)
        case ast.Name(id=name):
            if name not in names:
                raise _error(
                    f"Unknown name {name!r} (only pattern captures can be referenced)", expr, filename
                )
            return _EName(name)
        case ast.Attribute(value=base, attr=attr):
            if attr.startswith("_"):
                raise _error(f"Access to private attribute {attr!r} is not allowed", expr, filename)
            return _EAttr(sub(base), attr)
        case ast.Subscript(value=base, slice=subscript):
            compiled_base = sub(base)
            if isinstance(subscript, ast.Slice):
                lower = None if subscript.lower is None else sub(subscript.lower)
                upper = None if subscript.upper is None else sub(subscript.upper)
                step = None if subscript.step is None else sub(subscript.step)
                return _ESubscript(compiled_base, _ESlice(lower, upper, step))
            return _ESubscript(compiled_base, sub(subscript))
        case ast.UnaryOp(op=op, operand=operand):
            if not isinstance(op, (ast.Not, ast.USub, ast.UAdd)):
                raise _error("Unsupported unary operator", expr, filename)
            return _EUnary(op, sub(operand))
        case ast.BoolOp(op=op, values=values):
            if not isinstance(op, (ast.And, ast.Or)):
                raise _error("Unsupported boolean operator", expr, filename)
            return _EBool(op, tuple(sub(value) for value in values))
        case ast.BinOp(left=left, op=op, right=right):
            if not isinstance(op, _ARITHMETIC_OPS):
                raise _error("Unsupported binary operator (only + - * // % are allowed)", expr, filename)
            return _EBin(op, sub(left), sub(right))
        case ast.Compare(left=left, ops=ops, comparators=comparators):
            for op in ops:
                if not isinstance(op, _COMPARE_OPS):
                    raise _error("Unsupported comparison operator", expr, filename)
            return _ECompare(
                sub(left),
                tuple(ops),
                tuple(sub(item) for item in comparators),
            )
        case ast.IfExp(test=test, body=body, orelse=orelse):
            return _EIfExp(sub(test), sub(body), sub(orelse))
        case ast.List(elts=elts):
            return _EList(tuple(sub(item) for item in elts))
        case ast.Tuple(elts=elts):
            return _ETuple(tuple(sub(item) for item in elts))
        case ast.Call(
            func=ast.Attribute(value=ast.Name(id="symbols"), attr=method),
            args=args,
            keywords=keywords,
        ):
            if not allow_symbols:
                raise _error("Macro function does not declare a symbols parameter; symbols cannot be used", expr, filename)
            if method not in _SYMBOLS_METHODS:
                raise _error(f"SymbolTable does not support method {method!r}", expr, filename)
            if len(args) != 1 or keywords:
                raise _error(f"symbols.{method} expects exactly one positional argument", expr, filename)
            return _ESymbolsCall(method, sub(args[0]))
        case ast.Call(func=ast.Name(id="len"), args=[arg], keywords=[]):
            return _ELen(sub(arg))
        case ast.Call(
            func=ast.Name(id="isinstance"),
            args=[value, type_expr],
            keywords=[],
        ):
            return _EIsInstance(sub(value), _compile_isinstance_types(type_expr, filename))
        case ast.Call():
            raise _error(
                "Unsupported function call (only len / isinstance / whitelisted symbols methods are allowed)",
                expr,
                filename,
            )
        case _:
            raise _error(f"Unsupported expression: {type(expr).__name__}", expr, filename)


def _int_or_none(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise MacroEvaluationError("Slice indices must be integers or None")


def _number(value: object) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MacroEvaluationError("Arithmetic only supports numbers")
    return value


def _compare_pair(op: ast.cmpop, left: object, right: object) -> bool:
    if isinstance(op, ast.Eq):
        return bool(left == right)
    if isinstance(op, ast.NotEq):
        return bool(left != right)
    if isinstance(op, ast.Is):
        return left is right
    if isinstance(op, ast.IsNot):
        return left is not right
    if isinstance(op, (ast.In, ast.NotIn)):
        if not isinstance(right, (list, tuple, str, bytes)):
            raise MacroEvaluationError("The right side of in/not in must be a list/tuple/str/bytes")
        member = left in cast(Any, right)
        return not member if isinstance(op, ast.NotIn) else member
    ordered = (
        not isinstance(left, bool)
        and not isinstance(right, bool)
        and isinstance(left, (int, float, str, bytes))
        and isinstance(right, (int, float, str, bytes))
        and (
            (isinstance(left, (int, float)) and isinstance(right, (int, float)))
            or type(left) is type(right)
        )
    )
    if not ordered:
        raise MacroEvaluationError("Unsupported comparison operands")
    lv = cast(Any, left)
    rv = cast(Any, right)
    if isinstance(op, ast.Lt):
        return bool(lv < rv)
    if isinstance(op, ast.LtE):
        return bool(lv <= rv)
    if isinstance(op, ast.Gt):
        return bool(lv > rv)
    if isinstance(op, ast.GtE):
        return bool(lv >= rv)
    raise MacroEvaluationError("Unsupported comparison operator")


def _eval_expr(
    expr: _Expr, env: Mapping[str, object], symbols: SymbolTable
) -> object:
    """Evaluate a compiled pure expression inside the safe whitelist."""

    def sub(item: _Expr) -> object:
        return _eval_expr(item, env, symbols)

    match expr:
        case _EConst(value=value):
            return value
        case _EName(name=name):
            if name not in env:
                raise MacroEvaluationError(f"Unbound variable {name!r}")
            return env[name]
        case _EAttr(value=base, attr=attr):
            obj = sub(base)
            if not isinstance(obj, ast.AST):
                raise MacroEvaluationError("Only public attributes of AST nodes can be accessed")
            try:
                return getattr(obj, attr)
            except AttributeError as exc:
                raise MacroEvaluationError(f"AST node has no attribute {attr!r}") from exc
        case _ESubscript(value=base, key=key):
            obj = sub(base)
            if not isinstance(obj, (list, tuple, str, bytes)):
                raise MacroEvaluationError("Subscript access is only supported on list/tuple/str/bytes")
            if isinstance(key, _ESlice):
                index: object = slice(
                    None if key.lower is None else _int_or_none(sub(key.lower)),
                    None if key.upper is None else _int_or_none(sub(key.upper)),
                    None if key.step is None else _int_or_none(sub(key.step)),
                )
            else:
                raw_index = sub(key)
                if isinstance(raw_index, bool) or not isinstance(raw_index, int):
                    raise MacroEvaluationError("Subscript index must be an integer")
                index = raw_index
            try:
                return cast(Any, obj)[index]
            except (IndexError, TypeError) as exc:
                raise MacroEvaluationError(str(exc)) from exc
        case _EUnary(op=op, operand=operand):
            value = sub(operand)
            if isinstance(op, ast.Not):
                return not bool(value)
            if isinstance(op, ast.USub):
                return -_number(value)
            if isinstance(op, ast.UAdd):
                return +_number(value)
            raise MacroEvaluationError("Unsupported unary operator")
        case _EBool(op=op, values=values):
            is_and = isinstance(op, ast.And)
            result: object = True if is_and else False
            for item in values:
                result = sub(item)
                if is_and and not result:
                    return result
                if not is_and and result:
                    return result
            return result
        case _EBin(op=op, left=left, right=right):
            lv = _number(sub(left))
            rv = _number(sub(right))
            try:
                if isinstance(op, ast.Add):
                    return lv + rv
                if isinstance(op, ast.Sub):
                    return lv - rv
                if isinstance(op, ast.Mult):
                    return lv * rv
                if isinstance(op, ast.FloorDiv):
                    return lv // rv
                if isinstance(op, ast.Mod):
                    return lv % rv
            except ZeroDivisionError as exc:
                raise MacroEvaluationError(str(exc)) from exc
            raise MacroEvaluationError("Unsupported binary operator")
        case _ECompare(left=left, ops=ops, comparators=comparators):
            current = sub(left)
            for op, comparator in zip(ops, comparators, strict=True):
                following = sub(comparator)
                if not _compare_pair(op, current, following):
                    return False
                current = following
            return True
        case _EIfExp(test=test, body=body, orelse=orelse):
            if bool(sub(test)):
                return sub(body)
            return sub(orelse)
        case _EList(items=items):
            return [sub(item) for item in items]
        case _ETuple(items=items):
            return tuple(sub(item) for item in items)
        case _ELen(arg=arg):
            length = _sequence_length(sub(arg))
            if length is None:
                raise MacroEvaluationError("len() only supports list/tuple/str/bytes")
            return length
        case _EIsInstance(value=value, types=types):
            return isinstance(sub(value), types)
        case _ESymbolsCall(method=method, arg=arg):
            raw = sub(arg)
            if not isinstance(raw, str):
                raise MacroEvaluationError("Arguments to symbols methods must be strings")
            if method == "is_global":
                return symbols.is_global(raw)
            if method == "kind_of":
                return symbols.kind_of(raw)
            raise MacroEvaluationError(f"SymbolTable does not support method {method!r}")
        case _ESlice():
            raise MacroEvaluationError("Slices can only be used as subscripts")
        case _:
            raise MacroEvaluationError("Unsupported expression node")


def _ast_constructor_type(func: ast.expr, filename: str) -> type[ast.AST] | None:
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "ast"
    ):
        return _resolve_ast_class(func, filename)
    return None


def _compile_template(
    expr: ast.expr,
    names: frozenset[str],
    filename: str,
    *,
    allow_symbols: bool = False,
) -> object:
    """Compile a return expression into a declarative template (ast constructors + captures + safe expressions)."""

    def sub_template(item: ast.expr) -> object:
        return _compile_template(item, names, filename, allow_symbols=allow_symbols)

    if isinstance(expr, ast.Call):
        node_type = _ast_constructor_type(expr.func, filename)
        if node_type is not None:
            if expr.args:
                raise _error("ast constructors in templates only support keyword arguments", expr, filename)
            if any(keyword.arg is None for keyword in expr.keywords):
                raise _error("Templates do not support **kwargs expansion", expr, filename)
            fields: list[tuple[str, object]] = []
            seen: set[str] = set()
            for keyword in expr.keywords:
                assert keyword.arg is not None
                field_name = keyword.arg
                if field_name not in node_type._fields:
                    raise _error(
                        f"{node_type.__name__} has no field {field_name!r}",
                        keyword.value,
                        filename,
                    )
                if field_name in seen:
                    raise _error(f"Duplicate template field {field_name!r}", keyword.value, filename)
                seen.add(field_name)
                fields.append((field_name, sub_template(keyword.value)))
            return _TNode(node_type, tuple(fields))
    if isinstance(expr, ast.Name):
        if expr.id not in names:
            raise _error(
                f"Template references unknown name {expr.id!r} (only pattern captures can be referenced)",
                expr,
                filename,
            )
        return _TCapture(expr.id)
    if isinstance(expr, ast.Constant):
        value = expr.value
        if (
            value is None
            or value is Ellipsis
            or isinstance(value, (bool, int, float, complex, str, bytes))
        ):
            return value
        raise _error("Template does not support this constant", expr, filename)
    if isinstance(expr, ast.List):
        return _TList(tuple(sub_template(item) for item in expr.elts))
    if isinstance(expr, ast.Tuple):
        return _TTuple(tuple(sub_template(item) for item in expr.elts))
    if isinstance(expr, ast.Starred):
        raise _error("Templates do not support * expansion; capture the whole list and reference it directly", expr, filename)
    return _TComputed(
        _compile_expr(expr, names, filename, allow_symbols=allow_symbols)
    )


def _clone(value: object) -> object:
    if isinstance(value, ast.AST):
        return copy.deepcopy(value)
    if isinstance(value, list):
        return copy.deepcopy(cast(list[object], value))
    if isinstance(value, tuple):
        return copy.deepcopy(cast(tuple[object, ...], value))
    return value


def _instantiate(
    spec: object, env: Mapping[str, object], symbols: SymbolTable
) -> object:
    if isinstance(spec, _TNode):
        values: dict[str, object] = {}
        for field_name, field_spec in spec.fields:
            values[field_name] = _instantiate(field_spec, env, symbols)
        constructor = cast(Callable[..., ast.AST], spec.node_type)
        return constructor(**values)
    if isinstance(spec, _TCapture):
        if spec.name not in env:
            raise MacroEvaluationError(f"Unbound capture variable {spec.name!r}")
        return _clone(env[spec.name])
    if isinstance(spec, _TComputed):
        return _clone(_eval_expr(spec.expr, env, symbols))
    if isinstance(spec, _TList):
        return [_instantiate(item, env, symbols) for item in spec.items]
    if isinstance(spec, _TTuple):
        return tuple(_instantiate(item, env, symbols) for item in spec.items)
    return spec


@dataclass(frozen=True, slots=True)
class MacroRule:
    """A rule compiled from one case of an @macro function."""

    subject_name: str
    pattern: _Pattern
    guard: _Expr | None
    template: object

    def match(
        self, node: ast.AST, symbols: SymbolTable
    ) -> dict[str, object] | None:
        captures: dict[str, object] = {}
        if not _match_pattern(self.pattern, node, captures):
            return None
        captures[self.subject_name] = node
        if self.guard is not None and not bool(
            _eval_expr(self.guard, captures, symbols)
        ):
            return None
        return captures

    def expand(self, env: Mapping[str, object], symbols: SymbolTable) -> ast.AST:
        subject = env.get(self.subject_name, _MISSING)
        template = self.template
        if isinstance(template, _TCapture):
            value = env.get(template.name, _MISSING)
            if value is subject and isinstance(value, ast.AST):
                return value
        result = _instantiate(template, env, symbols)
        if not isinstance(result, ast.AST):
            raise MacroEvaluationError(
                f"Template result must be ast.AST, got {type(result).__name__}"
            )
        return result


def compile_macro_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    filename: str = "<unknown>",
) -> list[MacroRule]:
    """Statically validate an ``@macro`` function and compile it into a list of rules (in case order)."""
    if not isinstance(node, ast.FunctionDef):
        raise _error("Macro functions must be a plain def, not async def", node, filename)
    decorators = node.decorator_list
    if len(decorators) != 1 or not is_macro_decorator(decorators[0]):
        raise _error("Macro functions must have exactly one @macro decorator and no other decorators", node, filename)
    params = node.args
    if (
        params.posonlyargs
        or len(params.args) not in (1, 2)
        or params.vararg is not None
        or params.kwonlyargs
        or params.kwarg is not None
        or params.defaults
    ):
        raise _error(
            "Macro functions must have one or two (second named symbols) positional parameters without defaults",
            node,
            filename,
        )
    subject_name = params.args[0].arg
    symbols_param = len(params.args) == 2
    if symbols_param:
        if params.args[1].arg != "symbols":
            raise _error("The second parameter must be named symbols", params.args[1], filename)
    elif subject_name == "symbols":
        raise _error("Macro function parameter cannot be named symbols", params.args[0], filename)
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Match):
        raise _error("Macro function body must be a single match statement (an optional docstring is allowed)", node, filename)
    match_stmt = body[0]
    if not (
        isinstance(match_stmt.subject, ast.Name)
        and match_stmt.subject.id == subject_name
    ):
        raise _error("The match subject must be the macro function parameter", match_stmt, filename)
    cases = list(match_stmt.cases)
    if not cases:
        raise _error("match must have at least one case", match_stmt, filename)

    rules: list[MacroRule] = []
    for index, case in enumerate(cases):
        case_body = case.body
        if len(case_body) != 1:
            raise _error(
                "Each case body must be a single return statement", case.pattern, filename
            )
        statement = case_body[0]
        if not isinstance(statement, ast.Return):
            raise _error(
                "Each case body must be a single return statement", statement, filename
            )
        return_value = statement.value
        if return_value is None or (
            isinstance(return_value, ast.Constant) and return_value.value is None
        ):
            is_last = index == len(cases) - 1
            wildcard = (
                isinstance(case.pattern, ast.MatchAs)
                and case.pattern.pattern is None
                and case.pattern.name is None
            )
            if not (is_last and wildcard and case.guard is None):
                raise _error(
                    "return None is only allowed in the final unguarded case _ branch",
                    case.pattern,
                    filename,
                )
            continue
        pattern, capture_names = _compile_pattern(case.pattern, filename)
        if subject_name in capture_names:
            raise _error(
                f"Capture variable cannot have the same name as macro function parameter {subject_name!r}",
                case.pattern,
                filename,
            )
        if "symbols" in capture_names:
            raise _error("symbols is reserved and cannot be used as a capture name", case.pattern, filename)
        allowed_names = capture_names | {subject_name}
        guard: _Expr | None = None
        if case.guard is not None:
            guard = _compile_expr(
                case.guard,
                allowed_names,
                filename,
                allow_symbols=symbols_param,
            )
        template = _compile_template(
            return_value,
            allowed_names,
            filename,
            allow_symbols=symbols_param,
        )
        rules.append(
            MacroRule(
                subject_name=subject_name,
                pattern=pattern,
                guard=guard,
                template=template,
            )
        )
    return rules
