# ast-macro

English | [简体中文](README.zh.md)

A **declarative** Python AST macro preprocessor built on the standard library `ast`.

`@macro` declarations are statically scanned and interpreted by the preprocessor: it never uses `exec`/`eval`, never imports user modules, and never calls user functions. Patterns use Python's native `match/case` syntax, templates are plain `ast.*` constructor expressions, and captures are ordinary variables—so pyright strict fully type-checks capture types and template types.

## Usage

```python
import ast

from ast_macro import macro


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


print("1")  # becomes my_print("1") after preprocessing
```

Run it:

```bash
uv run ast-macro examples/test.py
# or
uv run python -m ast_macro examples/test.py
```

Source-to-source translation (emit expanded source without executing):

```bash
uv run ast-macro --translate examples/test.py
uv run ast-macro --translate -o expanded.py examples/test.py
```

The library equivalents are `preprocess_source(...)` and `preprocess_path(...)`. Translation is based on `ast.unparse`, so comments and the original formatting are not preserved (`@macro` declarations are kept; at runtime they become error-raising stubs).

Plain `python examples/test.py` also runs directly: at runtime `@macro` replaces each macro function with a stub that raises `MacroRuntimeError` when called, so macros are not expanded and normal code is unaffected. Macro functions have no runtime semantics and cannot be called at runtime.

## Declaration syntax

`@macro` decorates a plain function returning `ast.AST | None`. The signature is either a single parameter `(node)` or two parameters where the second must be named `symbols: SymbolTable` (optional at declaration level; if declared, the preprocessor injects the symbol table for the current scope):

- Function body: optional docstring + a single `match <param>:` statement;
- Each `case` is one rule: `case pattern [if guard]: return <template>`;
- A final `case _: return None` only satisfies pyright's exhaustiveness check and registers no rule;
- Cases are checked in order (first match wins); if none match, macros from outer scopes are tried;
- The macro function declaration is kept in the output AST and is not macro-expanded; at runtime the decorator replaces it with an error-raising stub.

### Allowed pattern subset

- `ast.X(...)` class patterns with **keyword fields only** (e.g. `func=...`, `args=...`); fields must be in `X._fields`;
- Capture variables `name`, wildcard `_`;
- Literals: `"print"`, `1`, `True`, `None`, etc. (strict type matching: `True` does not match `1`);
- Sequence patterns `[...]` / `(...)` and `*rest` star captures;
- Or-patterns `p1 | p2` and as-patterns `p as name`;
- Guards `if expr` using safe pure expressions (see below).

Not supported: mapping patterns `{...}`, value patterns (dotted names), class patterns on non-`ast` classes, positional class patterns (e.g. `ast.Call(ast.Name(...))`), or `case X: return None` (only the final `case _: return None` is allowed).

### Allowed pure expressions (guard and template value computations)

- Pattern captures and the macro function parameter (the matched node itself);
- Constants, lists/tuples;
- Subscripts/slices and public non-underscore attributes of AST nodes (e.g. `args[0].value`, `name.id`);
- Boolean/comparison/conditional expressions and numeric arithmetic (`+ - * // %`);
- `len(...)`, `isinstance(x, int | ast.Constant | (int, str, ...))` (builtin numeric/string types and `ast.X` node classes);
- When the macro declares a `symbols` parameter: `symbols.is_global(name)`, `symbols.kind_of(name)` (with `name` as a string expression).

Arbitrary function calls, imports, private attributes, f-strings, comprehensions, lambdas, etc. are forbidden.

### Allowed template subset

- `ast.X(**fields)` constructors (field names validated, nestable, including field-less nodes such as `ast.Load()`);
- Pattern captures (AST nodes, lists, or primitive values; deep-copied as needed);
- Literals, lists/tuples, and the safe pure expressions above (e.g. `ast.Constant(value=v + 1)`);
- The template root must be an `ast.AST` node; `*` expansion is not supported (capture the whole list and reference it directly), and multi-statement blocks are not supported.

## Scopes

Macros follow lexical scoping and only affect code **textually after** the declaration:

- `@macro` functions must be direct statements of a `Module` / `FunctionDef` / `AsyncFunctionDef` / `ClassDef` body;
- Module-level macros affect subsequent code (including subsequently defined function/class bodies);
- Macros defined inside a function/class only apply within that scope and nested scopes and do not leak outside;
- Inner scopes inherit outer scopes and take precedence over them; within a scope, declaration order decides precedence;
- A function body is expanded at its definition point using the macros active at that point.

## Symbol table awareness (`symbols`)

When a macro function declares the second parameter `symbols: SymbolTable`, guards and templates can query name resolution at the current AST position through read-only whitelisted methods:

```python
PI = 3.141592653


@macro
def inline_pi(node: ast.AST, symbols: SymbolTable) -> ast.AST | None:
    match node:
        case ast.Name(id="PI", ctx=ast.Load()) if symbols.is_global("PI"):
            return ast.Constant(value=3.141592653)
        case _:
            return None
```

- `SymbolTable.is_global(name) -> bool`: whether the name resolves to the module/builtin (global) scope at the current lexical position, rather than a parameter, local variable, closure free variable, class-local variable, or comprehension variable;
- `SymbolTable.kind_of(name) -> NameKind`: `"global" | "local" | "free" | "class" | "comprehension" | "parameter" | "unknown"`;
- Declaration rules: the second parameter of a two-parameter macro must be named `symbols`, and all parameters must have no defaults; using `symbols` in a macro that does not declare it is an error; `symbols` is reserved and cannot be used as a capture name;
- Before expansion, the preprocessor statically analyzes the whole AST's lexical scopes (parameters, assignments, loops, `with`/`except`/`import`/`del`, walrus, `match` captures, `global`/`nonlocal`, function/class/comprehension/lambda scopes) and injects a read-only symbol table for the position of the matched node;
- Method calls are interpreted via a whitelist (`is_global`/`kind_of`, each taking one string argument) without executing user code;
- `SymbolTable` is only a compile-time context type: calling its public methods at runtime raises `MacroRuntimeError`; `@macro`-decorated macro functions are also replaced at runtime with stubs that raise `MacroRuntimeError` on call (only the preprocessor uses the internal live symbol table implementation).

Example results with the `inline_pi` rule:

| Location | `is_global("PI")` | Result |
|---|---|---|
| Module top level / plain function read | True | replaced |
| `def f(PI): return PI` parameter | False | not replaced |
| Read after `PI = 7` inside a function | False | not replaced |
| Nested closure referencing an outer local `PI` | False | not replaced |
| Read after a `global PI` declaration | True | replaced |
| Class body `PI = 1; x = PI` | False (`"class"`) | not replaced |
| Method body `def m(self): return PI` (skips class scope) | True | replaced |
| `[PI for PI in xs]` comprehension target | False (`"comprehension"`) | not replaced |
| `f(PI=n)` / `NUMS.PI` / `PI = 5` | pattern does not match | not replaced |

Note: the symbol table is computed on the **original AST before macro expansion**; constant inlining templates that introduce no new bindings are fully reliable, while bindings introduced by a template are not re-analyzed in v1; `is_global` only answers scope resolution and does not check whether a module-level `PI` is reassigned at runtime.

## Recursion and fuel

- Replacement results are fully traversed again (including children) until no rule matches, which enables recursive macros;
- Each replacement consumes 1 unit of fuel (default `DEFAULT_FUEL = 1000`); exhaustion or excessive nesting raises `MacroFuelExhausted`;
- A template that returns the original node (e.g. `return node`) is a no-op and consumes no fuel;
- Fuel is configurable via `run_code(..., fuel=N)`, `run_path(..., fuel=N)`, `preprocess_source(..., fuel=N)`, or the CLI `--fuel N`.

## Types and checking

- Static type checkers directly check pattern capture types (e.g. `args=args` infers `list[ast.expr]`, `Name(id=name)` infers `name: str`), guard expressions, `ast.*` template fields, and the `@macro` decorator signature;
- Uses modern Python 3.15 syntax (PEP 695 generics such as `def macro[F: ...]` and `def _visit_scope_node[T: ...]`, plus default lazy annotations), so `from __future__ import annotations` is unnecessary;
- pyright `strict` is configured in `pyproject.toml` under `[tool.pyright]`, covering `src/`, `tests/`, and `examples/`:

```bash
uv run pyright
```

## API

- `macro`: compile-time marker decorator; at runtime it replaces the macro function with a stub that raises `MacroRuntimeError` when called
- `SymbolTable`, `NameKind`: symbol table context type and scope kinds
- `MacroTransformer(*, fuel=DEFAULT_FUEL, filename="<unknown>")`: scope-aware, recursively expanding AST transformer
- `preprocess_source(source, filename="<string>", *, fuel)`: pure static expansion returning the transformed source string (executes no user code)
- `preprocess_path(path, *, fuel)`: read a file (respecting PEP 263 encoding declarations) and return the expanded source string
- `run_code(source, filename, namespace, *, fuel)` / `run_path(path, namespace, *, fuel)`: statically expand, then compile and execute
- `DEFAULT_FUEL`, `MacroFuelExhausted`, `MacroSyntaxError`, `MacroEvaluationError`, `MacroRuntimeError`
- `main()`: CLI entry point (supports `--fuel N`, `--translate/-t`, `-o/--output FILE`)

## Known limitations

- `@macro` can only decorate a plain `def` (not `async def`); signatures must have 1 or 2 parameters (the second named `symbols`), no defaults, and `@macro` must be the only decorator;
- Macro functions have no runtime semantics: at runtime they are replaced with stubs raising `MacroRuntimeError`, and `SymbolTable` public methods also raise that exception at runtime; testing macro logic must go through the preprocessor (`preprocess_source` / `run_code`);
- Patterns only support `ast.X(...)` keyword-field form; positional class patterns, mapping patterns, and value patterns are not supported; Python `match` patterns are not first-class values and cannot be reused across macros;
- Guards and templates only interpret whitelisted pure expressions and do not support arbitrary function calls; `ast.X` type references must be written literally as `ast.X`;
- Templates do not support `*` expansion or multi-statement blocks; macro function bodies are not macro-expanded;
- The symbol table is analyzed on the original AST before macro expansion; when uncertain, `kind_of` returns `"unknown"` (`is_global` is False and the rule is conservatively skipped); module-level constants reassigned at runtime are not tracked;
- Imports are not intercepted, so imported modules are not automatically preprocessed.

