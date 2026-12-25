import ast
import unittest

from ast_macro import (
    MacroEvaluationError,
    MacroRuntimeError,
    MacroSyntaxError,
    SymbolTable,
    macro,
    preprocess_source,
)

PRELUDE = "import ast\nfrom ast_macro import SymbolTable, macro\n\n"

PI_MACRO = '''\
PI = 3.141592653


@macro
def inline_pi(node: ast.AST, symbols: SymbolTable) -> ast.AST | None:
    match node:
        case ast.Name(id="PI", ctx=ast.Load()) if symbols.is_global("PI"):
            return ast.Constant(value=3.141592653)
        case _:
            return None

'''


def transformed_lines(source: str) -> list[str]:
    expanded = preprocess_source(source, "<test>")
    return [line.strip() for line in expanded.splitlines()]


class IsGlobalTest(unittest.TestCase):
    def test_is_global_scope_resolution(self) -> None:
        source = PRELUDE + PI_MACRO + '''\
a = PI
b = f(PI=a)
c = NUMS.PI
PI = 5
d = f(PI=PI)


def keep_param(PI):
    return PI


def global_reader():
    return PI


def local_writer():
    PI = 7
    return PI


def closure_outer():
    PI = 7

    def inner():
        return PI

    return inner


def global_decl():
    global PI
    return PI


class C:
    PI = 1
    x = PI

    def m(self):
        return PI


class D:
    y = PI


vals = [PI for PI in range(3)]
vals2 = [PI for x in range(3)]
lam_bad = lambda PI: PI
lam_ok = lambda: PI
'''
        lines = transformed_lines(source)
        self.assertIn("a = 3.141592653", lines)
        self.assertIn("b = f(PI=a)", lines)
        self.assertIn("c = NUMS.PI", lines)
        self.assertIn("PI = 5", lines)
        self.assertIn("d = f(PI=3.141592653)", lines)
        self.assertIn("x = PI", lines)
        self.assertIn("y = 3.141592653", lines)
        self.assertIn("vals = [PI for PI in range(3)]", lines)
        self.assertIn("vals2 = [3.141592653 for x in range(3)]", lines)
        self.assertIn("lam_bad = lambda PI: PI", lines)
        self.assertIn("lam_ok = lambda: 3.141592653", lines)
        self.assertEqual(lines.count("return PI"), 3)
        self.assertEqual(lines.count("return 3.141592653"), 3)

    def test_is_global_with_clause_except_import_match_walrus(self) -> None:
        source = PRELUDE + PI_MACRO + '''\
def with_pi():
    with open("x") as PI:
        return PI


def except_pi():
    try:
        pass
    except Exception as PI:
        return PI


def import_pi():
    import foo as PI
    return PI


def walrus_pi():
    vals = [(PI := x) for x in range(3)]
    return PI


def match_pi(x):
    match x:
        case PI:
            return PI
    return None
'''
        lines = transformed_lines(source)
        self.assertEqual(lines.count("return PI"), 5)
        self.assertEqual(lines.count("return 3.141592653"), 0)

    def test_kind_of_all_scope_kinds(self) -> None:
        source = PRELUDE + '''\
@macro
def classify(node: ast.AST, symbols: SymbolTable) -> ast.AST | None:
    match node:
        case ast.Name(id="X", ctx=ast.Load()):
            return ast.Constant(value=symbols.kind_of("X"))
        case _:
            return None


a = X


def param(X):
    return X


def local():
    X = 1
    return X


def outer():
    X = 1

    def inner():
        return X

    return inner


class C:
    X = 1
    x = X

    def m(self):
        return X


vals = [X for X in range(3)]
vals2 = [X for _ in range(3)]
'''
        lines = transformed_lines(source)
        self.assertIn("a = 'global'", lines)
        self.assertIn("x = 'class'", lines)
        self.assertIn("vals = ['comprehension' for X in range(3)]", lines)
        self.assertIn("vals2 = ['global' for _ in range(3)]", lines)
        self.assertEqual(lines.count("return 'parameter'"), 1)
        self.assertEqual(lines.count("return 'local'"), 1)
        self.assertEqual(lines.count("return 'free'"), 1)
        self.assertEqual(lines.count("return 'global'"), 1)


class SymbolsValidationTest(unittest.TestCase):
    def test_symbols_requires_declared_parameter(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Name(id="PI", ctx=ast.Load()) if symbols.is_global("PI"):
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("does not declare a symbols parameter", str(context.exception))

    def test_second_parameter_must_be_symbols(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST, ctx: SymbolTable) -> ast.AST | None:
    match node:
        case ast.Name(id="PI", ctx=ast.Load()):
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("second parameter must be named symbols", str(context.exception))

    def test_symbols_parameter_cannot_have_default(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST, symbols: SymbolTable = SymbolTable()) -> ast.AST | None:
    match node:
        case ast.Name(id="PI", ctx=ast.Load()):
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("positional parameters without defaults", str(context.exception))

    def test_symbols_is_reserved_capture_name(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Name(id=symbols, ctx=ast.Load()):
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("symbols is reserved", str(context.exception))

    def test_unknown_symbol_table_method(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST, symbols: SymbolTable) -> ast.AST | None:
    match node:
        case ast.Name(id="PI", ctx=ast.Load()) if symbols.is_local("PI"):
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("SymbolTable does not support method", str(context.exception))

    def test_symbols_method_wrong_arity(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST, symbols: SymbolTable) -> ast.AST | None:
    match node:
        case ast.Name(id="PI", ctx=ast.Load()) if symbols.is_global():
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("expects exactly one positional argument", str(context.exception))

    def test_symbols_method_argument_must_be_string(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST, symbols: SymbolTable) -> ast.AST | None:
    match node:
        case ast.Name(id="X", ctx=ast.Load()) if symbols.is_global(123):
            return ast.Constant(value=1)
        case _:
            return None

y = X
'''
        with self.assertRaises(MacroEvaluationError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("must be strings", str(context.exception))


@macro
def sample_symbol_rule(
    node: ast.AST, symbols: SymbolTable
) -> ast.AST | None:
    match node:
        case ast.Name(id="PI", ctx=ast.Load()) if symbols.is_global("PI"):
            return ast.Constant(value=1)
        case _:
            return None


class SymbolTableRuntimeTest(unittest.TestCase):
    def test_symbol_table_and_macro_call_raise_at_runtime(self) -> None:
        table = SymbolTable()
        with self.assertRaises(MacroRuntimeError):
            table.is_global("PI")
        with self.assertRaises(MacroRuntimeError):
            table.kind_of("PI")
        node = ast.parse("PI", mode="eval").body
        with self.assertRaises(MacroRuntimeError) as context:
            sample_symbol_rule(node, table)
        self.assertIn("sample_symbol_rule", str(context.exception))


if __name__ == "__main__":
    unittest.main()