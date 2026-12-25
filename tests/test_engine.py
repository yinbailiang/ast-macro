import ast
import unittest
from typing import cast

from ast_macro import (
    DEFAULT_FUEL,
    MacroFuelExhausted,
    MacroSyntaxError,
    MacroTransformer,
)

PRELUDE = "import ast\nfrom ast_macro import macro\n\n"

PRINT_RULE = '''\
@macro
def print_rule(node: ast.AST) -> ast.AST | None:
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

'''


def transform(
    source: str, *, fuel: int = DEFAULT_FUEL
) -> tuple[str, MacroTransformer]:
    tree = ast.parse(source)
    transformer = MacroTransformer(fuel=fuel, filename="<test>")
    transformed = cast(ast.Module, transformer.visit(tree))
    ast.fix_missing_locations(transformed)
    return ast.unparse(transformed), transformer


def lines_of(source: str, *, fuel: int = DEFAULT_FUEL) -> tuple[list[str], MacroTransformer]:
    unparsed, transformer = transform(source, fuel=fuel)
    return [line.strip() for line in unparsed.splitlines()], transformer


class MacroTransformerTest(unittest.TestCase):
    def test_rewrites_matching_call(self) -> None:
        lines, _ = lines_of(PRELUDE + PRINT_RULE + 'print("1")\n')
        self.assertIn("my_print('1')", lines)
        self.assertNotIn("print('1')", lines)

    def test_post_order_rewrites_nested(self) -> None:
        lines, _ = lines_of(PRELUDE + PRINT_RULE + 'print(print("1"))\n')
        self.assertIn("my_print(my_print('1'))", lines)

    def test_literal_match_is_type_strict(self) -> None:
        source = PRELUDE + '''\
@macro
def one_to_two(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Constant(value=1):
            return ast.Constant(value=2)
        case _:
            return None

x = 1
y = True
'''
        lines, _ = lines_of(source)
        self.assertIn("x = 2", lines)
        self.assertIn("y = True", lines)

    def test_sequence_and_star_capture(self) -> None:
        source = PRELUDE + '''\
@macro
def drop_first(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(func=ast.Name(id="f"), args=[_first, *rest], keywords=[]):
            return ast.Call(
                func=ast.Name(id="g", ctx=ast.Load()),
                args=rest,
                keywords=[],
            )
        case _:
            return None

f(1, 2, 3)
'''
        lines, _ = lines_of(source)
        self.assertIn("g(2, 3)", lines)

    def test_or_and_as_pattern(self) -> None:
        source = PRELUDE + '''\
@macro
def rename_ab(node: ast.AST) -> ast.AST | None:
    match node:
        case (ast.Name(id="a") | ast.Name(id="b")) as name if name.id in ("a", "b"):
            return ast.Name(id="x", ctx=ast.Load())
        case _:
            return None

a + b
'''
        lines, _ = lines_of(source)
        self.assertIn("x + x", lines)

    def test_guard_with_len_and_subscript(self) -> None:
        source = PRELUDE + '''\
@macro
def wrap_print(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(func=ast.Name(id="print"), args=args) if len(args) == 1:
            return ast.Call(
                func=ast.Name(id="print", ctx=ast.Load()),
                args=[ast.Constant(value="wrapped"), args[0]],
                keywords=[],
            )
        case _:
            return None

print("x")
'''
        lines, _ = lines_of(source)
        self.assertIn("print('wrapped', 'x')", lines)

    def test_recursive_macro_with_guard_and_computed_value(self) -> None:
        source = PRELUDE + '''\
@macro
def bump(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(
            func=ast.Name(id="inc"),
            args=[ast.Constant(value=v)],
        ) if isinstance(v, int) and v < 3:
            return ast.Call(
                func=ast.Name(id="inc", ctx=ast.Load()),
                args=[ast.Constant(value=v + 1)],
                keywords=[],
            )
        case _:
            return None

inc(0)
'''
        lines, transformer = lines_of(source, fuel=10)
        self.assertIn("inc(3)", lines)
        self.assertEqual(transformer.fuel, 7)

    def test_identity_template_does_not_consume_fuel(self) -> None:
        source = PRELUDE + '''\
@macro
def identity_rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Constant(value=1):
            return node
        case _:
            return None

x = 1
'''
        lines, transformer = lines_of(source, fuel=5)
        self.assertIn("x = 1", lines)
        self.assertEqual(transformer.fuel, 5)

    def test_fuel_exhausted(self) -> None:
        source = PRELUDE + '''\
@macro
def wrap_all(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(args=args, keywords=keywords):
            return ast.Call(
                func=ast.Name(id="wrap", ctx=ast.Load()),
                args=args,
                keywords=keywords,
            )
        case _:
            return None

f(1)
'''
        transformer = MacroTransformer(fuel=5, filename="<test>")
        with self.assertRaises(MacroFuelExhausted):
            transformer.visit(ast.parse(source))
        self.assertEqual(transformer.fuel, 0)

    def test_growing_recursive_macro_raises_fuel_error(self) -> None:
        source = PRELUDE + '''\
@macro
def bad(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Name(id="a") as name:
            return ast.Call(
                func=ast.Name(id="g", ctx=ast.Load()),
                args=[name],
                keywords=[],
            )
        case _:
            return None

a
'''
        with self.assertRaises(MacroFuelExhausted):
            transform(source)

    def test_macro_declaration_must_be_direct_scope_statement(self) -> None:
        source = PRELUDE + '''\
if True:
    @macro
    def bad(node: ast.AST) -> ast.AST | None:
        match node:
            case ast.Constant(value=1):
                return ast.Constant(value=2)
            case _:
                return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            transform(source)
        self.assertIn("direct statements", str(context.exception))

    def test_macro_decorator_on_class_is_error(self) -> None:
        source = PRELUDE + '''\
@macro
class Bad:
    pass
'''
        with self.assertRaises(MacroSyntaxError) as context:
            transform(source)
        self.assertIn("only decorate functions", str(context.exception))

    def test_invalid_fuel(self) -> None:
        with self.assertRaises(ValueError):
            MacroTransformer(fuel=-1)


if __name__ == "__main__":
    unittest.main()