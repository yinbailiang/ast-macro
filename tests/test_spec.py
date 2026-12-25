import unittest

from ast_macro import (
    MacroEvaluationError,
    MacroSyntaxError,
    preprocess_source,
)

PRELUDE = "import ast\nfrom ast_macro import macro\n\n"


class DeclarationValidationTest(unittest.TestCase):
    def test_unknown_name_in_template(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(func=ast.Name(id="print")):
            return ast.Call(
                func=ast.Name(id="my_print", ctx=ast.Load()),
                args=missing,
                keywords=[],
            )
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("unknown name", str(context.exception))

    def test_unknown_pattern_field(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(foo=x):
            return x
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("has no matchable field", str(context.exception))

    def test_unknown_template_field(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call():
            return ast.Call(bad=[])
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("has no field", str(context.exception))

    def test_unsupported_template_call(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call():
            return helper(node)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("Unsupported function call", str(context.exception))

    def test_unsupported_guard_call(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call() if evil():
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("Unsupported function call", str(context.exception))

    def test_mapping_pattern_rejected(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case {"a": value}:
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("Mapping patterns are not supported", str(context.exception))

    def test_positional_class_pattern_rejected(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(ast.Name(id="print")):
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("only support keyword fields", str(context.exception))

    def test_return_none_must_be_final_wildcard(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Constant(value=1):
            return None
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("return None is only allowed", str(context.exception))

    def test_private_attribute_rejected(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call() if node._fields:
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("private attribute", str(context.exception))

    def test_invalid_isinstance_type(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(args=args) if isinstance(args, foo):
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("must be written as ast.", str(context.exception))

    def test_or_pattern_capture_mismatch(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Name(id=a) | ast.Name(ctx=b):
            return ast.Constant(value=1)
        case _:
            return None
'''
        with self.assertRaises(MacroSyntaxError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("must capture the same variables", str(context.exception))

    def test_template_result_must_be_ast(self) -> None:
        source = PRELUDE + '''\
@macro
def rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(func=ast.Name(id="f"), args=args):
            return args[0].value
        case _:
            return None

f(1)
'''
        with self.assertRaises(MacroEvaluationError) as context:
            preprocess_source(source, "<test>")
        self.assertIn("Template result must be ast.AST", str(context.exception))


if __name__ == "__main__":
    unittest.main()
