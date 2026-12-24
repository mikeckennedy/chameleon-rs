# The engine interface is ported from Chameleon's src/chameleon/compiler.py
# (`ExpressionEngine.parse`, `ExpressionCompiler.assign_value` / `assign_text` /
# `assign_bool`, `ExpressionTransform.__call__` applying the name rewriting to every
# statement) and the node types of astutil.py (`Symbol`, `Builtin`, `Static`, `Comment`,
# `TokenRef`) as codegen.py emits them, modified: the statements become a Python function,
# and sub-expressions the type asks the engine for are compiled natively.
"""The bridge that runs custom expression types (``chameleon_rs.tales`` says what one is).

The type runs at compile time, exactly as Chameleon calls it; its statements get Chameleon's
name rewriting and become a function the Rust VM calls (at the speed of a fallback
expression). If they read a name a ``<?python ?>`` block defined, the function's globals are the
namespace the block ran in. ``engine.parse(string)`` returns a compiler whose ``assign_value`` /
``assign_text`` / ``assign_bool`` emit a call to a sub-expression the Rust compiler compiles
natively, with the same TALES rules as everywhere else.
"""

from __future__ import annotations

import ast
import builtins
import copy
import inspect
import sys
from collections.abc import Callable, Iterable
from typing import Any, Optional, cast

from chameleon_rs._names import FRAME_BUILTINS, rebound
from chameleon_rs._rewrite import PARAMS, Rewriter, aliases_for, function
from chameleon_rs._scan import names_bound

# (expression text, 'value' | 'text' | 'bool', char_escape or None, s for assign_bool)
Request = tuple[str, str, Any, Any]


class Engine:
    """What a custom type sees as ``engine``."""

    def __init__(self) -> None:
        self.requests: list[Request] = []

    def parse(self, string: str, handle_errors: bool = True, char_escape: Any = None) -> Compiler:
        return Compiler(self, str(string), char_escape)


class Compiler:
    def __init__(self, engine: Engine, string: str, char_escape: Any) -> None:
        self.engine = engine
        self.string = string
        self.char_escape = char_escape

    def assign_value(self, target: ast.expr) -> list[ast.stmt]:
        return self.assign(target, 'value', None)

    def assign_text(self, target: ast.expr) -> list[ast.stmt]:
        return self.assign(target, 'text', None)

    def assign_bool(self, target: ast.expr, s: Any) -> list[ast.stmt]:
        return self.assign(target, 'bool', s)

    def assign(self, target: ast.expr, kind: str, s: Any) -> list[ast.stmt]:
        index = len(self.engine.requests)
        char_escape = None if self.char_escape is None else tuple(self.char_escape)
        self.engine.requests.append((self.string, kind, char_escape, s))
        call = ast.Call(func=ast.Name(id='__rs_sub', ctx=ast.Load()), args=[ast.Constant(index)], keywords=[])
        return [ast.Assign(targets=[target], value=call)]


class BlockName(ast.Name):
    """A ``Builtin`` that may be a local of Chameleon's render function: one a code block
    replaced, or one that sees what the blocks defined (`FRAME_BUILTINS`). The rewriter leaves
    it a plain name."""


# `locals()`, `vars()` and `dir()` see the locals of Chameleon's render function, so what the code
# blocks defined: here the globals of the function calling them. (`eval` and `exec` see both.)


def frame_locals() -> dict[str, Any]:
    return sys._getframe(1).f_globals


def frame_vars(*args: Any) -> Any:
    return vars(*args) if args else sys._getframe(1).f_globals


def frame_dir(*args: Any) -> list[str]:
    return dir(*args) if args else sorted(sys._getframe(1).f_globals)


FRAME_FUNCTIONS: dict[str, Callable[..., Any]] = {'locals': frame_locals, 'vars': frame_vars, 'dir': frame_dir}


class Lower(ast.NodeTransformer):
    """Chameleon's own node types, by class name (they may come from Chameleon's or our
    ``astutil``): a ``Symbol`` becomes a global bound to its value, a ``Builtin`` what that
    name is in Chameleon's render function (see ``builtin``), a ``Static`` a global evaluated
    once (codegen hoists it to module level); ``Comment`` and ``TokenRef`` statements are
    dropped."""

    def __init__(
        self, env: dict[str, Any], template_builtins: Iterable[str] = (), local_names: frozenset[str] = frozenset()
    ) -> None:
        self.env = env
        self.local_names = local_names
        self.template_builtins = frozenset(template_builtins)

    def builtin(self, name: str) -> ast.expr:
        """A ``Builtin`` is a bare name in Chameleon's generated code, not rewritten: one of
        the render function's locals (``econtext``, ``rcontext``, ``get``, ``getname``), a
        template builtin (z3c.pt's ``tales``), or a Python builtin. Any other name is left to
        the name rewriting (``translate`` and the other render defaults)."""
        if name in ('econtext', 'rcontext'):
            return ast.Name(id=name, ctx=ast.Load())
        if name in ('get', 'getname'):
            attr = 'get' if name == 'get' else 'get_name'
            return ast.Attribute(value=ast.Name(id='econtext', ctx=ast.Load()), attr=attr, ctx=ast.Load())
        if name in self.template_builtins:
            return ast.Subscript(
                value=ast.Name(id='__rs_tpl', ctx=ast.Load()), slice=ast.Constant(name), ctx=ast.Load()
            )
        if self.local_names and (
            name in FRAME_BUILTINS or name in self.local_names or rebound(name) in self.local_names
        ):
            return BlockName(id=name, ctx=ast.Load())
        if hasattr(builtins, name):
            return self.bind(getattr(builtins, name))
        return ast.Name(id=name, ctx=ast.Load())

    def bind(self, value: Any) -> ast.Name:
        name = f'__rs_symbol_{len(self.env)}'
        self.env[name] = value
        return ast.Name(id=name, ctx=ast.Load())

    def visit(self, node: ast.AST) -> Any:
        kind = type(node).__name__
        if kind == 'Symbol' and hasattr(node, 'value'):
            return self.bind(node.value)
        if kind == 'Builtin' and hasattr(node, 'id'):
            return self.builtin(cast('str', node.id))
        if kind == 'Static' and hasattr(node, 'value'):
            value = self.visit(cast('ast.AST', node.value))
            expression = ast.Expression(body=value)
            ast.fix_missing_locations(expression)
            namespace = {'__builtins__': builtins, **self.env}
            return self.bind(eval(compile(expression, '<static>', 'eval'), namespace))
        if kind in ('Comment', 'TokenRef'):
            return None
        return super().visit(node)

    def generic_visit(self, node: ast.AST) -> ast.AST:
        """``NodeTransformer.generic_visit`` on a copy: a type may hand out the same nodes for
        every expression (Zope's untrusted ``python:`` shares one ``Static`` per builtin), and
        Chameleon's code generator leaves them as they are, so lowering must not change them."""
        new = copy.copy(node)
        for field, old in ast.iter_fields(node):
            if isinstance(old, list):
                values: list[Any] = []
                for item in old:
                    if isinstance(item, ast.AST):
                        item = self.visit(item)
                        if item is None:
                            continue
                        if not isinstance(item, ast.AST):
                            values.extend(item)
                            continue
                    values.append(item)
                setattr(new, field, values)
            elif isinstance(old, ast.AST):
                value = self.visit(old)
                if value is None:
                    delattr(new, field)
                else:
                    setattr(new, field, value)
        return new


class BridgeRewriter(Rewriter):
    """The rewriter for a type's statements, in a template whose code blocks defined
    ``lower.local_names``."""

    def __init__(self, lower: Lower, aliases: dict[str, str]) -> None:
        super().__init__(
            aliases,
            lower.template_builtins,
            own=is_bridge_name,
            local_names=set(lower.local_names),
            attributes=False,
        )
        self.lower = lower

    def visit_BlockName(self, node: BlockName) -> ast.AST:
        self.uses_locals = True
        return self.frame_function(node.id) or ast.Name(id=node.id, ctx=ast.Load())

    def transform(self, node: ast.Name) -> ast.AST:
        visited = super().transform(node)
        if isinstance(node.ctx, ast.Load) and isinstance(visited, ast.Call) and len(visited.args) == 2:
            # `get('locals', locals)`
            function = self.frame_function(node.id)
            if function is not None:
                visited.args[1] = function
        return visited

    def frame_function(self, name: str) -> Optional[ast.Name]:
        """Ours for ``locals``, ``vars`` or ``dir`` read by the type's own function: in a function
        or a lambda in it, they see that one's locals, as in Chameleon."""
        if not self.lower.local_names or self.functions or len(self.scopes) > 1 or name not in FRAME_FUNCTIONS:
            return None
        return self.lower.bind(FRAME_FUNCTIONS[name])


def is_bridge_name(name: str) -> bool:
    """The names the bridge's own statements use (not reachable from template text, whose
    expressions are compiled by the native compiler)."""
    return name in ('__rs_sub', '__rs_result', '__rs_tpl') or name.startswith('__rs_symbol_')


def build(
    factory: Callable[[str], Any],
    expression: str,
    *,
    default_is_marker: bool,
    attrs: Optional[dict[str, str]],
    lookup_attr: Callable[[Any, str], Any],
    template_builtins: Iterable[str] = (),
    local_names: Iterable[str] = (),
) -> tuple[Any, list[Request], Optional[tuple[Any, ...]]]:
    """Runs the custom type and compiles its statements to
    ``f(econtext, rcontext, default_marker, builtins, sub)``. Returns the function, the
    sub-expressions it asked for (index order), for the Rust compiler to compile, and ``None``.

    If the statements read a name a code block defined (``local_names``), the first item is the
    function's code instead, and the last one the defaults of its other parameters, which hold
    what the globals of ``f`` hold otherwise: a render makes the function, with its namespace
    (see `_rewrite.namespace`) as the globals.

    Exceptions the type raises propagate (``ExpressionError`` drives the Interpolator's retry,
    as in Chameleon).
    """
    engine = Engine()
    target = ast.Name(id='__rs_result', ctx=ast.Store())
    statements = list(factory(expression)(target, engine))
    env: dict[str, Any] = {'__lookup_attr': lookup_attr, '__rs_attrs': attrs}
    names = frozenset(local_names)
    lower = Lower(env, template_builtins, names)
    lowered = [s for s in (lower.visit(stmt) for stmt in statements) if s is not None]
    rewriter = BridgeRewriter(lower, aliases_for(default_is_marker, attrs))
    body = [rewriter.visit(stmt) for stmt in lowered]
    body.append(ast.Return(value=ast.Name(id='__rs_result', ctx=ast.Load())))
    # Chameleon generates source from these statements, so contexts do not matter there (a
    # type may load its `target`, a Store name); round-tripping through source does the same.
    module = ast.Module(body=body, type_ignores=[])
    ast.fix_missing_locations(module)
    body = ast.parse(ast.unparse(module)).body
    params = (*PARAMS, '__rs_sub')
    if not names or not rewriter.uses_locals:
        return function('__rs_custom', params, body, rewriter, env), engine.requests, None
    # What the statements bind of the block's names is the block's (`global`), not a local. And
    # the namespace has `translate` and the like already, or what a block made of them.
    rebinds = sorted(names & names_bound(body)[0])
    if rebinds:
        body.insert(0, ast.Global(names=rebinds))
    rewriter.locals.clear()
    func = function('__rs_custom', (*params, *env), body, rewriter, {})
    # A nested function's: free-threaded CPython leaves any other for the garbage collector, and
    # with it the namespace and all of the render's data.
    code = func.__code__.replace(co_flags=func.__code__.co_flags | inspect.CO_NESTED)
    return code, engine.requests, tuple(env.values())
