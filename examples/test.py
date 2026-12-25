import ast
from typing import Any

from ast_macro import SymbolTable, macro


def my_print(*args: object, **kwargs: Any) -> None:
    print("[my_print]", *args, **kwargs)


def other_print(*args: object, **kwargs: Any) -> None:
    print("[other_print]", *args, **kwargs)


@macro
def print_to_my_print(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(
            func=ast.Name(id="print"),
            args=args,
            keywords=keywords,
        ):
            return ast.Call(
                func=ast.Name(id="my_print", ctx=ast.Load()),
                args=args,
                keywords=keywords,
            )
        case _:
            return None


print("1")


def local_scope_demo() -> None:
    # Macros defined inside a function only apply within local_scope_demo and override the outer print macro
    @macro
    def local_print(node: ast.AST) -> ast.AST | None:
        match node:
            case ast.Call(
                func=ast.Name(id="print"),
                args=args,
                keywords=keywords,
            ):
                return ast.Call(
                    func=ast.Name(id="other_print", ctx=ast.Load()),
                    args=args,
                    keywords=keywords,
                )
            case _:
                return None

    print("2")


local_scope_demo()
print("3")

PI = 3.141592653


@macro
def inline_pi(node: ast.AST, symbols: SymbolTable) -> ast.AST | None:
    match node:
        case ast.Name(id="PI", ctx=ast.Load()) if symbols.is_global("PI"):
            return ast.Constant(value=3.141592653)
        case _:
            return None


def shadowed_pi(PI: float) -> float:
    return PI


print(PI)
print(shadowed_pi(1.0))
