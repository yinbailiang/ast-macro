# ast-macro

[English](README.md) | 简体中文

基于标准库 `ast` 的**声明式** Python AST 宏预处理器。

`@macro` 声明由预处理器静态扫描并解释：**不 `exec`/`eval`、不 import 用户模块、不调用用户函数**。模式直接使用 Python 原生 `match/case`，模板直接写 `ast.*` 构造表达式，捕获就是普通变量，因此 pyright strict 可以完整检查捕获类型与模板类型。

## 使用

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


print("1")  # 预处理后变成 my_print("1")
```

运行：

```bash
uv run ast-macro examples/test.py
# 或
uv run python -m ast_macro examples/test.py
```

源到源翻译模式（只输出展开后的源码，不执行脚本）：

```bash
uv run ast-macro --translate examples/test.py
uv run ast-macro --translate -o expanded.py examples/test.py
```

库接口等价于 `preprocess_source(...)` 与 `preprocess_path(...)`。翻译基于 `ast.unparse`，不会保留注释和原始格式（`@macro` 声明会保留，运行时变为抛错占位函数）。

普通 `python examples/test.py` 也可直接运行：`@macro` 运行时会把宏函数替换为调用即抛 `MacroRuntimeError` 的占位函数，因此宏不会展开，正常代码不受影响；宏函数没有运行时语义，不能在运行时调用。

## 声明语法

`@macro` 装饰一个普通函数，返回 `ast.AST | None`；签名可以是单参数 `(node)`，也可以是两参数且第二个必须命名为 `symbols: SymbolTable`（声明层面可选，声明后预处理器注入当前作用域的符号表）：

- 函数体：可选 docstring + 单个 `match <参数>:`；
- 每个 `case` 一条规则：`case 模式 [if 守卫]: return <模板>`；
- 最后一个 `case _: return None` 仅用于满足 pyright 的穷尽性检查，不注册为规则；
- 多个 `case` 按顺序匹配（先匹配先赢）；都未命中时继续尝试外层作用域的宏；
- 宏函数声明由预处理器保留在输出 AST 中，不参与宏展开；运行时 `@macro` 装饰器将其替换为调用即抛 `MacroRuntimeError` 的占位函数。

### 允许的模式子集

- `ast.X(...)` 类模式，仅支持**关键字字段**（如 `func=...`、`args=...`），字段必须在 `X._fields` 中；
- 捕获变量 `name`、通配 `_`；
- 字面量：`"print"`、`1`、`True`、`None` 等（按类型严格匹配，`True` 不匹配 `1`）；
- 序列模式 `[...]` / `(...)`、`*rest` 星号捕获；
- 或模式 `p1 | p2`、绑定模式 `p as name`；
- 守卫 `if expr`：支持安全纯表达式（见下）。

不支持：映射模式 `{...}`、值模式（点号名字）、非 `ast` 类的类模式、位置参数类模式（如 `ast.Call(ast.Name(...))`）、`case X: return None`（只能最后 `case _: return None`）。

### 允许的纯表达式（守卫与模板中的原始值运算）

- 模式捕获变量、宏函数参数（被匹配的节点本身）；
- 常量、列表/元组；
- 下标/切片、AST 节点的公开非下划线属性（如 `args[0].value`、`name.id`）；
- 布尔/比较/条件表达式、数字算术（`+ - * // %`）；
- `len(...)`、`isinstance(x, int | ast.Constant | (int, str, ...))`（内置数值/字符串类型与 `ast.X` 节点类）；
- 若宏声明了 `symbols` 形参：`symbols.is_global(name)`、`symbols.kind_of(name)`（`name` 为字符串表达式）。

禁止任意函数调用、导入、私有属性、f-string、推导式、lambda 等。

### 允许的模板子集

- `ast.X(**fields)` 构造器（字段名校验、可嵌套，含 `ast.Load()` 等无字段节点）；
- 模式捕获变量（AST 节点、列表、原始值均可，按需深拷贝）；
- 字面量、列表/元组，以及上面的安全纯表达式（如 `ast.Constant(value=v + 1)`）；
- 模板根必须是 `ast.AST` 节点；不支持 `*` 展开（可捕获整个列表后直接引用）与多语句块。

## 作用域

按词法作用域生效，宏声明只影响其**文本位置之后**的代码：

- `@macro` 函数必须是 `Module` / `FunctionDef` / `AsyncFunctionDef` / `ClassDef` 体的直接语句；
- 模块内宏作用于其后代码（含其后定义的函数/类体）；
- 函数/类体内定义的宏只在该作用域及其嵌套作用域生效，不泄漏到外部；
- 内层作用域继承外层，匹配顺序为**内层优先于外层**，同层按声明顺序优先；
- 函数体在定义位置按当时生效的宏展开。

## 符号表感知（`symbols`）

宏函数声明第二个形参 `symbols: SymbolTable` 后，可以在守卫/模板中查询当前 AST 位置的名字解析（只读白名单方法）：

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

- `SymbolTable.is_global(name) -> bool`：该名字在当前词法位置是否解析到模块/内建（global）作用域，而不是参数、局部变量、闭包 free variable、类局部变量或推导式变量；
- `SymbolTable.kind_of(name) -> NameKind`：`"global" | "local" | "free" | "class" | "comprehension" | "parameter" | "unknown"`；
- 声明与规则：两参宏的第二个参数必须叫 `symbols`，参数都必须无默认值；未声明 `symbols` 的宏在守卫里使用 `symbols` 会报错；`symbols` 是保留名，不能作为捕获变量；
- 预处理器在展开前对整棵 AST 做静态作用域分析（参数、赋值/循环/with/except/import/del、walrus、match 捕获、global/nonlocal、函数/类/推导式/lambda 作用域），按被匹配节点所在位置注入只读符号表；
- 方法调用按白名单解释（`is_global`/`kind_of` 各一个字符串参数），不执行用户代码；
- `SymbolTable` 只是编译期上下文类型：运行时调用其公开方法会抛 `MacroRuntimeError`；`@macro` 装饰后的宏函数在运行时也已被替换为调用即抛 `MacroRuntimeError` 的占位函数（只有预处理器使用内部 live 符号表实现）。

示例（`inline_pi` 规则下）：

| 位置 | `is_global("PI")` | 结果 |
|---|---|---|
| 模块顶层 / 普通函数读取 | True | 替换 |
| `def f(PI): return PI` 参数 | False | 不替换 |
| 函数内赋值 `PI = 7` 后读取 | False | 不替换 |
| 嵌套闭包引用外层局部 `PI` | False | 不替换 |
| `global PI` 声明后读取 | True | 替换 |
| 类体 `PI = 1; x = PI` | False（`"class"`） | 不替换 |
| 方法体 `def m(self): return PI`（跳过 class scope） | True | 替换 |
| `[PI for PI in xs]` 推导式目标 | False（`"comprehension"`） | 不替换 |
| `f(PI=n)` / `NUMS.PI` / `PI = 5` | 模式本身不匹配 | 不替换 |

注意：符号表基于**宏展开前的原始 AST** 计算；常量内联这类不引入新绑定的模板完全可靠，若模板生成了新的赋值/绑定，v1 不会重新分析；`is_global` 只判断作用域解析，不检查模块级 `PI` 是否在运行时被重新赋值。

## 递归与燃料

- 替换结果会重新完整遍历（含子节点）直到不再命中，支持递归宏；
- 每次替换消耗 1 点燃料，默认 `DEFAULT_FUEL = 1000`；耗尽或嵌套过深抛 `MacroFuelExhausted`；
- 模板返回原节点（如 `return node`）视为无操作，不消耗燃料；
- 可通过 `run_code(..., fuel=N)` / `run_path(..., fuel=N)` / `preprocess_source(..., fuel=N)` 或 CLI `--fuel N` 调整。

## 类型与检查

- 类型检查器能直接检查模式捕获类型（如 `args=args` 推导为 `list[ast.expr]`、`Name(id=name)` 的 `name` 为 `str`）、守卫表达式、`ast.*` 模板字段与 `@macro` 装饰器签名；
- 使用 Python 3.15 现代语法（PEP 695 泛型 `def macro[F: ...]`、`def _visit_scope_node[T: ...]` 等）与默认惰性注解，无需 `from __future__ import annotations`；
- pyright `strict` 配置在 `pyproject.toml` 的 `[tool.pyright]`，覆盖 `src/`、`tests/`、`examples/`：

```bash
uv run pyright
```

## API

- `macro`：编译期标记装饰器；运行时把宏函数替换为调用即抛 `MacroRuntimeError` 的占位函数
- `SymbolTable`, `NameKind`：符号表上下文类型与作用域分类
- `MacroTransformer(*, fuel=DEFAULT_FUEL, filename="<unknown>")`：作用域感知、递归展开的 AST 变换器
- `preprocess_source(source, filename="<string>", *, fuel)`：纯静态展开，返回源码字符串（不执行任何用户代码）
- `preprocess_path(path, *, fuel)`：读取文件（尊重 PEP 263 编码声明）并返回展开后的源码字符串
- `run_code(source, filename, namespace, *, fuel)` / `run_path(path, namespace, *, fuel)`：静态展开后编译执行
- `DEFAULT_FUEL`, `MacroFuelExhausted`, `MacroSyntaxError`, `MacroEvaluationError`, `MacroRuntimeError`
- `main()`：CLI 入口（支持 `--fuel N`、`--translate/-t`、`-o/--output FILE`）

## 已知限制

- `@macro` 只能装饰普通 `def`（不能是 `async def`），签名必须是 1 个参数或 2 个参数（第二个为 `symbols`），无默认值，且只能有 `@macro` 一个装饰器；
- 宏函数没有运行时语义：运行时被替换为抛 `MacroRuntimeError` 的占位函数，`SymbolTable` 公开方法运行时也抛该异常，测试宏逻辑需经过预处理器（`preprocess_source`/`run_code`）；
- 模式只支持 `ast.X(...)` 关键字字段形式，不支持位置参数类模式、映射模式、值模式；Python 的 `match` 模式不是一等值，不能跨宏复用；
- 守卫/模板只解释白名单纯表达式，不支持任意函数调用；`ast.X` 类型引用必须写成 `ast.X` 字面形式；
- 模板不支持 `*` 展开和多语句块；宏函数体不参与宏展开；
- 符号表按宏展开前的原始 AST 分析；无法确定时 `kind_of` 返回 `"unknown"`（`is_global` 为 False，保守跳过）；不跟踪模块级常量被运行时重新赋值；
- 不拦截 import，被导入的模块不会自动预处理。

