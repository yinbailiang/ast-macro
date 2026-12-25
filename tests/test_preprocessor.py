import contextlib
import io
import os
import tempfile
import unittest

from ast_macro import (
    MacroFuelExhausted,
    MacroRuntimeError,
    main,
    preprocess_path,
    preprocess_source,
    run_code,
    run_path,
)

MACRO_SOURCE = '''\
import ast
from ast_macro import macro


def my_print(*args):
    print("my:", *args)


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
print("2")
'''


class PreprocessorTest(unittest.TestCase):
    def test_run_code_expands_macro(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_code(MACRO_SOURCE, "<test>")
        self.assertEqual(out.getvalue().splitlines(), ["my: 1", "my: 2"])

    def test_preprocess_source_returns_expanded_code(self) -> None:
        expanded = preprocess_source(MACRO_SOURCE, "<test>")
        lines = [line.strip() for line in expanded.splitlines()]
        self.assertIn("@macro", lines)
        self.assertIn("my_print('1')", lines)
        self.assertIn("my_print('2')", lines)
        self.assertNotIn("print('1')", lines)
        self.assertNotIn("print('2')", lines)

    def test_run_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "demo.py")
            with open(path, "w", encoding="utf-8") as f:
                f.write(MACRO_SOURCE)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                run_path(path)
        self.assertEqual(out.getvalue().splitlines(), ["my: 1", "my: 2"])

    def test_preprocess_path_returns_expanded_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "demo.py")
            with open(path, "w", encoding="utf-8") as f:
                f.write(MACRO_SOURCE)
            translated = preprocess_path(path)
        lines = [line.strip() for line in translated.splitlines()]
        self.assertIn("my_print('1')", lines)
        self.assertIn("my_print('2')", lines)
        self.assertNotIn("print('1')", lines)

    def test_cli_translate_to_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "demo.py")
            with open(path, "w", encoding="utf-8") as f:
                f.write(MACRO_SOURCE)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["--translate", path])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("my_print('1')", text)
        self.assertNotIn("my: 1", text)  # the script was not executed

    def test_cli_translate_to_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_path = os.path.join(tmp, "demo.py")
            out_path = os.path.join(tmp, "expanded.py")
            with open(src_path, "w", encoding="utf-8") as f:
                f.write(MACRO_SOURCE)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["--translate", "-o", out_path, src_path])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue(), "")
            with open(out_path, encoding="utf-8") as f:
                translated = f.read()
            self.assertIn("my_print('1')", translated)
            run_out = io.StringIO()
            with contextlib.redirect_stdout(run_out):
                run_path(out_path)
        self.assertEqual(run_out.getvalue().splitlines(), ["my: 1", "my: 2"])

    def test_cli_output_requires_translate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "demo.py")
            out_path = os.path.join(tmp, "expanded.py")
            with open(path, "w", encoding="utf-8") as f:
                f.write(MACRO_SOURCE)
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as context:
                    main(["-o", out_path, path])
        self.assertEqual(context.exception.code, 2)

    def test_cli_translate_respects_fuel(self) -> None:
        source = '''\
import ast
from ast_macro import macro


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
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "demo.py")
            with open(path, "w", encoding="utf-8") as f:
                f.write(source)
            with self.assertRaises(MacroFuelExhausted):
                main(["--translate", "--fuel", "5", path])

    def test_cli_runs_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "demo.py")
            with open(path, "w", encoding="utf-8") as f:
                f.write(MACRO_SOURCE)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["--fuel", "100", path])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().splitlines(), ["my: 1", "my: 2"])

    def test_macro_only_applies_after_definition(self) -> None:
        source = '''\
import ast
from ast_macro import macro


def tag(*args):
    print("tag:", *args)


print("before")


@macro
def print_to_tag(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(func=ast.Name(id="print"), args=args, keywords=keywords):
            return ast.Call(
                func=ast.Name(id="tag", ctx=ast.Load()),
                args=args,
                keywords=keywords,
            )
        case _:
            return None


print("after")
'''
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_code(source, "<test>")
        self.assertEqual(out.getvalue().splitlines(), ["before", "tag: after"])

    def test_scope_inherit_shadow_and_no_leak(self) -> None:
        source = '''\
import ast
from ast_macro import macro


def my_print(*args):
    print("my:", *args)


def local_print(*args):
    print("local:", *args)


@macro
def module_print(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(func=ast.Name(id="print"), args=args, keywords=keywords):
            return ast.Call(
                func=ast.Name(id="my_print", ctx=ast.Load()),
                args=args,
                keywords=keywords,
            )
        case _:
            return None


print("global")


def outer():
    @macro
    def local_rule(node: ast.AST) -> ast.AST | None:
        match node:
            case ast.Call(func=ast.Name(id="print"), args=args, keywords=keywords):
                return ast.Call(
                    func=ast.Name(id="local_print", ctx=ast.Load()),
                    args=args,
                    keywords=keywords,
                )
            case _:
                return None

    print("inside")

    def inner():
        print("nested")

    inner()


outer()
print("after")
'''
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_code(source, "<test>")
        self.assertEqual(
            out.getvalue().splitlines(),
            ["my: global", "local: inside", "local: nested", "my: after"],
        )

    def test_function_defined_before_macro_uses_no_macro(self) -> None:
        source = '''\
import ast
from ast_macro import macro


def my_print(*args):
    print("my:", *args)


def f():
    print("in f")


@macro
def print_rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(func=ast.Name(id="print"), args=args, keywords=keywords):
            return ast.Call(
                func=ast.Name(id="my_print", ctx=ast.Load()),
                args=args,
                keywords=keywords,
            )
        case _:
            return None


f()
print("after")
'''
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_code(source, "<test>")
        self.assertEqual(out.getvalue().splitlines(), ["in f", "my: after"])

    def test_run_code_fuel_exhausted(self) -> None:
        source = '''\
import ast
from ast_macro import macro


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
        with self.assertRaises(MacroFuelExhausted):
            run_code(source, "<test>", fuel=5)

    def test_preprocess_source_expands_function_scope_macro(self) -> None:
        source = '''\
import ast
from ast_macro import macro


def outer(*args):
    print("outer:", *args)


def f():
    @macro
    def local_rule(node: ast.AST) -> ast.AST | None:
        match node:
            case ast.Call(func=ast.Name(id="print"), args=args, keywords=keywords):
                return ast.Call(
                    func=ast.Name(id="outer", ctx=ast.Load()),
                    args=args,
                    keywords=keywords,
                )
            case _:
                return None

    print("in")


print("out")
'''
        expanded = preprocess_source(source, "<test>")
        lines = [line.strip() for line in expanded.splitlines()]
        self.assertIn("outer('in')", lines)
        self.assertNotIn("print('in')", lines)
        self.assertIn("print('out')", lines)
        self.assertIn("@macro", lines)

    def test_preprocess_source_does_not_execute_user_code(self) -> None:
        source = '''\
import ast
from ast_macro import macro

raise RuntimeError("must not run")


@macro
def print_rule(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Call(func=ast.Name(id="print"), args=args, keywords=keywords):
            return ast.Call(
                func=ast.Name(id="my_print", ctx=ast.Load()),
                args=args,
                keywords=keywords,
            )
        case _:
            return None


print("1")
'''
        expanded = preprocess_source(source, "<test>")
        lines = [line.strip() for line in expanded.splitlines()]
        self.assertIn("raise RuntimeError('must not run')", lines)
        self.assertIn("my_print('1')", lines)

    def test_macro_function_call_at_runtime_raises(self) -> None:
        source = '''\
import ast
from ast_macro import macro


@macro
def rename_a(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Name(id="a"):
            return ast.Name(id="x", ctx=ast.Load())
        case _:
            return None


node = ast.parse("a", mode="eval").body
print(ast.unparse(rename_a(node)))
'''
        with self.assertRaises(MacroRuntimeError) as context:
            run_code(source, "<test>")
        self.assertIn("rename_a", str(context.exception))


if __name__ == "__main__":
    unittest.main()