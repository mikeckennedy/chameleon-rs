# Ported from Chameleon's src/chameleon/compiler.py (the render function's bindings of
# `translate`, `decode` and `on_error_handler`, `visit_CodeBlock`) and astutil.py
# (NameLookupRewriteVisitor's functions, lambdas and classes), modified: the rewritten expression
# becomes a function taking the scope, instead of code inlined into a generated render function;
# code blocks and the expressions that use their local names run in a per-render namespace.
"""The exact fallback for Python expressions the native fast path does not cover."""

from __future__ import annotations

import ast
import builtins
import contextlib
import dis
import sys
import sysconfig
import textwrap
import types
import warnings
from collections.abc import Callable, Generator, Iterable
from typing import Any, Optional, cast

from chameleon_rs._match import CLASS_NAMES, MatchRewriter
from chameleon_rs._names import BUILTINS, DEFAULTS, TARGET_LANGUAGE, econtext_name
from chameleon_rs._scan import (
    all_parameters,
    binds_name,
    declared_nonlocal,
    names_bound,
    nonlocal_names,
    type_parameter_names,
    yields,
)

# The parameters of a compiled expression: the scope, the render context, the default marker
# (the `default` alias) and the template builtins' values.
PARAMS = ('econtext', 'rcontext', '__rs_default', '__rs_tpl')


def compile_expression(
    tree: ast.Expression,
    default_is_marker: bool | str,
    attrs: Optional[dict[str, str]],
    lookup_attr: Callable[[Any, str], Any],
    template_builtins: Iterable[str] = (),
    constants: Optional[dict[Any, Any]] = None,
    local_names: Optional[set[str]] = None,
) -> tuple[Any, list[str], list[str], bool, bool]:
    """Compile a parsed expression to ``f(econtext, rcontext, default_marker, builtins)``.

    ``default_is_marker`` and ``attrs`` are the compile-time aliases in effect where the
    expression appears (``attrs`` is the element's static attributes, or ``None`` outside
    every element).

    Returns the function, the scope names it reads and writes (sorted), whether it uses
    ``econtext`` or ``rcontext`` as a value (then any name may be read), and whether it
    reads a name a code block defined (``local_names``): then the first item is instead a
    code object to evaluate in the render's namespace (see `namespace`). ``constants`` is
    the template's constant cache (see `constant`).

    The function's globals hold only builtins, ``lookup_attr`` and the ``attrs`` dict, never
    the template, so a template cannot be kept alive through its own expressions.
    """
    if constants is not None:
        tree = ConstantKeeper(constants).visit(tree)
    rewriter = Rewriter(aliases_for(default_is_marker, attrs), template_builtins, local_names=local_names)
    body = rewriter.visit(tree.body)
    if rewriter.uses_locals:
        expression = ast.fix_missing_locations(ast.Expression(body=body))
        code = code_of(expression, '<template expression>', 'eval')
        return code, sorted(rewriter.reads), sorted(rewriter.writes), True, True
    func = function(
        '__rs_expression',
        PARAMS,
        [ast.Return(value=body)],
        rewriter,
        {'__lookup_attr': lookup_attr, '__rs_attrs': attrs},
    )
    return func, sorted(rewriter.reads), sorted(rewriter.writes), rewriter.dynamic, False


def compile_code(
    source: str,
    local_names: set[str],
    bound_names: set[str],
    template_builtins: Iterable[str] = (),
    constants: Optional[dict[Any, Any]] = None,
) -> Any:
    """`visit_CodeBlock`: a ``<?python ?>`` block's statements (dedented, surrounding
    newlines stripped), rewritten like expressions (an assignment stores in the scope), as
    a code object run in the render's namespace (see `namespace`).

    The names the block defines (a ``def``, a ``class``, an import) join ``local_names`` for
    the rest of its macro or slot fill; ``bound_names`` collects the ones the render function
    itself binds (where Chameleon's generated code reads an unset one as an unbound local).
    """
    # Chameleon's code generator parses with an empty filename (it shows in a SyntaxError).
    tree = ast.parse(textwrap.dedent(source.strip('\n')), '')
    if yields(tree):
        # The render function is a generator: nothing runs (the caller checks `yields`).
        return None
    if constants is not None:
        tree = ConstantKeeper(constants).visit(tree)
    # `attributes=False`: `obj.name` falling back to `obj['name']` is `PythonExpr`'s, which a
    # code block doesn't go through. (It would also turn `obj.name = 1` into an assignment to a
    # call, a `SyntaxError`.)
    rewriter = Rewriter({}, template_builtins, local_names=local_names, code_block=True, attributes=False)
    rewriter.own_econtext = binds_name(tree, 'econtext')
    body = rewriter.statements(tree.body)
    bound_names.update(names_bound(body)[0])
    module = ast.fix_missing_locations(ast.Module(body=body, type_ignores=[]))
    return code_of(module, '<template code>', 'exec')


def aliases_for(default_is_marker: bool | str, attrs: Optional[dict[str, str]]) -> dict[str, str]:
    """The compile-time aliases: ``default_is_marker`` is ``True`` for the marker, or
    ``'target_language'`` inside ``i18n:target``."""
    aliases = {}
    if default_is_marker == TARGET_LANGUAGE:
        aliases['default'] = TARGET_LANGUAGE
    elif default_is_marker:
        aliases['default'] = '__rs_default'
    if attrs is not None:
        aliases['attrs'] = '__rs_attrs'
    return aliases


def function(
    name: str,
    params: Iterable[str],
    body: list[ast.stmt],
    rewriter: Rewriter,
    env: dict[str, Any],
) -> types.FunctionType:
    """Compiles ``def name(*params): body`` (already rewritten) in a module whose globals are
    ``env``, binding the render-function locals the body uses first."""
    bindings: list[ast.stmt] = [
        ast.Assign(
            targets=[ast.Name(id=local, ctx=ast.Store())],
            value=ast.Subscript(value=econtext_name(), slice=ast.Constant(DEFAULTS[local]), ctx=ast.Load()),
        )
        for local in sorted(rewriter.locals)
    ]
    arguments = ast.arguments(
        posonlyargs=[], args=[ast.arg(arg=p) for p in params], kwonlyargs=[], kw_defaults=[], defaults=[]
    )
    definition = ast.FunctionDef(name=name, args=arguments, body=bindings + body, decorator_list=[], type_params=[])
    module = ast.Module(body=[definition], type_ignores=[])
    ast.fix_missing_locations(module)
    code = code_of(module, '<template expression>', 'exec')
    # Like the namespace Chameleon execs its generated module in: `__builtins__` is the dict.
    namespace: dict[str, Any] = {'__builtins__': builtins.__dict__, **MODULE_GLOBALS, **env}
    exec(code, namespace)  # noqa: S102 - code built from the template's own expressions
    # Taken out of its globals: left there, the function would reach itself through
    # `__globals__`, a cycle only the collector frees once a reload drops the program.
    return namespace.pop(name)


def code_of(tree: ast.Module | ast.Expression, filename: str, mode: str) -> types.CodeType:
    """``tree`` compiled, or its source where the compiler refuses the tree itself: a constant of
    ours that ``ast.parse`` never makes, or a target it only accepts from the parser. For a walrus
    whose target became ``econtext['x']``, that raises the ``SyntaxError`` Chameleon's generated
    module raises."""
    # The second attempt is outside the handler: an error in it would keep the first one as its
    # context, whose frames hold the tree, and a deep tree must not outlive this call (see
    # `with_python_stack` in errors.rs).
    with contextlib.suppress(TypeError, ValueError):
        return compile(tree, filename, mode)
    return compile(ast.unparse(tree), filename, mode)


def namespace(lookup_attr: Callable[[Any, str], Any], defaults: dict[str, Any]) -> dict[str, Any]:
    """A render's namespace for code blocks: the locals of Chameleon's render function
    (`translate`, `decode`, `on_error_handler` bound from the scope), module globals, and
    whatever the blocks define. The VM sets ``econtext``, ``rcontext`` and the template
    builtins in it before each use."""
    ns = {'__builtins__': builtins.__dict__, **MODULE_GLOBALS, '__lookup_attr': lookup_attr}
    for local, key in DEFAULTS.items():
        if key in defaults:
            ns[local] = defaults[key]
    return ns


def raise_name_error(name: str) -> Any:
    raise NameError(f'name {name!r} is not defined')


class ScopeNames:
    """``names.Point`` is the scope's ``Point``, looked up when the pattern is tried. Every
    attribute is a lookup (`__getattribute__`): the object has none of its own that a scope
    name could be mistaken for (``case names.x``, with ``names`` in the render data)."""

    __slots__ = ('econtext',)

    def __init__(self, econtext: Any) -> None:
        self.econtext = econtext

    def __getattribute__(self, name: str) -> Any:
        econtext = object.__getattribute__(self, 'econtext')
        if name == CLASS_NAMES:
            # The caller is the class body trying the pattern, its locals the class's namespace.
            return ClassNames(econtext, sys._getframe(1).f_locals)
        return econtext.get_name(name)


class ClassNames:
    """``names.__rs_class__.Point`` is the class body's ``Point`` if it is bound by then, and
    otherwise the scope's: what a read of a class's name is anywhere else in its body."""

    __slots__ = ('econtext', 'names')

    def __init__(self, econtext: Any, names: Any) -> None:
        self.econtext = econtext
        self.names = names

    def __getattribute__(self, name: str) -> Any:
        try:
            return object.__getattribute__(self, 'names')[name]
        except KeyError:
            return object.__getattribute__(self, 'econtext').get_name(name)


# `__default` is a module global of Chameleon's generated code, which an expression can name.
# The rest are our own: an expression naming one gets a `NameError` (see `_names.is_ours`).
MODULE_GLOBALS = {
    '__default': sys.intern('__default__'),
    '__rs_name_error': raise_name_error,
    '__rs_names_of': ScopeNames,
    '__rs_globals__': globals,
    '__rs_locals__': locals,
}


class Rewriter(MatchRewriter):
    """Rewrites all of Python's syntax. The code that gives names a scope of their own is here
    (functions, classes, comprehensions, handlers); `NameRewriter` has the names themselves.

    Like Chameleon's visitor, scopes do not chain: a nested lambda sees only its own
    parameters, and a `def` or an import adds its name to the scope it appears in for good.
    """

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST | list[ast.stmt]:
        return self.function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST | list[ast.stmt]:
        return self.function(node)

    def function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.AST | list[ast.stmt]:
        # Chameleon binds a function's name before it visits anything else, so `@f` on
        # `def f`, or `def f(x=f)`, with `f` in the render data doesn't read it (an
        # `UnboundLocalError` there). An `async def`'s name is bound after its decorators,
        # defaults and annotations are evaluated, as in Chameleon and Python.
        # So is a function in a class body, which Chameleon can't run (its name is the
        # template's there only if the body declares it `global`).
        late = isinstance(node, ast.AsyncFunctionDef) or self.in_class_body()
        if not late:
            self.bind(node.name)
        node.decorator_list = [self.visit(decorator) for decorator in node.decorator_list]
        # A function's parameters, and what its body defines, are plain names inside it only.
        scope = self.scopes[-1]
        before = set(scope)
        outermost = self.template_names is None
        if outermost:
            self.template_names = before
        type_names = type_parameter_names(node)
        try:
            # Its type parameters are names for all of it but the decorators and the defaults.
            # Their bounds are evaluated in a scope that doesn't see its parameters, so they
            # are visited first.
            with self.plain(type_names):
                self.type_parameters(node)
            self.defaults(node.args)
            bound = late and self.bind(node.name)
            if bound:
                before.add(node.name)
            with self.plain(type_names):
                for arg in all_parameters(node.args):
                    self.visit(arg)
                if node.returns is not None:
                    node.returns = self.visit(node.returns)
                self.class_names.append(None)
                self.declared.append(names_bound(node.body)[1])
                self.functions += 1
                try:
                    # The function runs once a class being defined around it is bound. A
                    # name it or a function inside it declares `nonlocal` is a local of the
                    # function that binds it, not a store in the scope, which `nonlocal`
                    # can't name (`SyntaxError: no binding for nonlocal`, in Chameleon too).
                    nonlocals = nonlocal_names(node)
                    self.function_locals.append(nonlocals)
                    with self.plain(self.defining), self.plain(nonlocals):
                        node.body = self.statements(node.body)
                finally:
                    self.function_locals.pop()
                    self.functions -= 1
                    self.declared.pop()
                    self.class_names.pop()
            if bound:
                # A type parameter of its own name (`async def f[f]`) ended with the function.
                scope.add(node.name)
        finally:
            scope.intersection_update(before | self.kept)
            if outermost:
                self.template_names = None
        return self.stored(node, [node.name])

    def defaults(self, args: ast.arguments) -> None:
        """Visits the defaults of ``args``: before its parameters are names and outside a
        lambda's scope, so `def f(a=a)` reads the template's `a` (or the class's), as in
        Python and Chameleon."""
        args.defaults = [self.visit(default) for default in args.defaults]
        args.kw_defaults = [default and self.visit(default) for default in args.kw_defaults]

    def visit_Lambda(self, node: ast.Lambda) -> ast.AST:
        self.defaults(node.args)
        # Its body is a scope of its own, which doesn't see a class's names.
        self.scopes.append(set())
        self.declared.append(set())
        try:
            for arg in all_parameters(node.args):
                self.visit(arg)
            self.class_names.append(None)
            try:
                node.body = self.visit(node.body)
            finally:
                self.class_names.pop()
            return node
        finally:
            self.declared.pop()
            self.scopes.pop()

    def comprehension(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp) -> ast.AST:
        # In a class body a comprehension is a scope of its own that doesn't see the class's
        # names, as a method doesn't: only its first iterable is evaluated in the class body.
        # So is a comprehension inside that one (`[[a for a in row] for row in rows]`).
        if not self.in_class_body() and not self.comprehensions:
            return self.generic_visit(node)
        first = node.generators[0]
        first.iter = self.visit(first.iter)
        # Its targets are its own names, as in Python (elsewhere they are stores in the
        # scope, as in Chameleon). Only the names it binds: in `for obj.x in items`, `obj` is
        # read.
        targets = [
            n.id
            for g in node.generators
            for n in ast.walk(g.target)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        ]
        self.class_names.append(None)
        self.declared.append(set())
        self.comprehensions += 1
        late = self.late
        if isinstance(node, ast.GeneratorExp) and self.functions == 0:
            # It may run after the class statement, when the class is bound.
            self.late = late | self.defining
        try:
            with self.plain(targets):
                first.target = self.visit(first.target)
                first.ifs = [self.visit(test) for test in first.ifs]
                node.generators[1:] = [self.visit(generator) for generator in node.generators[1:]]
                if isinstance(node, ast.DictComp):
                    node.key = self.visit(node.key)
                    node.value = self.visit(node.value)
                else:
                    node.elt = self.visit(node.elt)
        finally:
            self.late = late
            self.comprehensions -= 1
            self.declared.pop()
            self.class_names.pop()
        return node

    visit_ListComp = comprehension
    visit_SetComp = comprehension
    visit_DictComp = comprehension
    visit_GeneratorExp = comprehension

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST | list[ast.stmt]:
        # A class body is Python's: what it binds (an assignment, an annotation, a method)
        # is the class's attribute, read as a plain name in the body itself. Chameleon stores
        # an assignment there in the template scope like any other, so `class C: v = 3` has
        # no `C.v` (and its dataclasses no fields). Functions in the body don't see those
        # names, as in Python: an assignment in a method is still a store in the scope.
        # Its decorators, bases and keywords are evaluated before its name is bound: in
        # `class Base(Base)` the base is the scope's `Base`.
        node.decorator_list = [self.visit(decorator) for decorator in node.decorator_list]
        outermost = self.template_names is None
        if outermost:
            self.template_names = set(self.scopes[-1])
        try:
            # Its type parameters are names for the rest of it: `class Box[T](list[T])`.
            with self.plain(type_parameter_names(node)) as type_names:
                self.class_definition(node, type_names)
        finally:
            if outermost:
                self.template_names = None
        # Again: a type parameter of its own name (`class Box[Box]`) ended with the class.
        self.bind(node.name)
        return self.stored(node, [node.name])

    def class_definition(self, node: ast.ClassDef, type_names: list[str]) -> None:
        node.bases = [self.visit(base) for base in node.bases]
        node.keywords = [self.visit(keyword) for keyword in node.keywords]
        # Nor is it bound while its body runs: outside a function `class Base: b = Base` reads
        # the scope's `Base` (a class's own earlier value, if a block already defined one).
        # Its methods run later and read the class. Inside a function the name is that
        # function's local, unbound in the body, as in Python.
        scope = self.scopes[-1]
        binds = not self.in_class_body() and not self.is_global(node.name)
        # (A type parameter of its own name, `class Box[Box]`, is not the name bound already.)
        known = (scope - set(type_names)) | self.defining
        deferred = binds and self.functions == 0 and node.name not in known
        if deferred:
            self.defining.add(node.name)
        else:
            self.bind(node.name)
        try:
            self.type_parameters(node)
            names, global_names = names_bound(node.body, class_body=True)
            self.class_names.append(names - global_names - declared_nonlocal(node.body))
            self.declared.append(global_names)
            try:
                node.body = self.statements(node.body)
            finally:
                self.class_names.pop()
                self.declared.pop()
        finally:
            if deferred:
                self.defining.discard(node.name)
        if deferred:
            self.bind(node.name)

    def visit_TypeAlias(self, node: ast.TypeAlias) -> ast.AST | list[ast.stmt]:
        # `type Alias[T] = list[T]` binds its name as a `def` does (Chameleon stores it in the
        # scope, which no `type` statement can: a `SyntaxError`). Its value is evaluated
        # later, as a bound is: once the name is bound, so `type Tree = list[Tree]` reads the
        # alias itself.
        self.bind(node.name.id)
        with self.plain(type_parameter_names(node)), self.annotation_scope():
            node.type_params = [self.visit(param) for param in node.type_params]
            node.value = self.visit(node.value)
        return self.stored(node, [node.name.id])

    def type_parameters(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        with self.annotation_scope():
            node.type_params = [self.visit(param) for param in node.type_params]

    @contextlib.contextmanager
    def annotation_scope(self) -> Generator[None]:
        """For visiting a type parameter's bound or a `type` statement's value. It is
        evaluated later, once a class being defined around it is bound, in a scope of its own
        that reads a class body's names from the finished class: those stay plain names,
        which Python compiles so."""
        lazy, self.lazy = self.lazy, True
        try:
            with self.plain(self.defining):
                yield
        finally:
            self.lazy = lazy

    def visit_Try(self, node: ast.Try | ast.TryStar) -> ast.AST:
        # A handler unbinds its name when it ends. One that was a plain name already (a `def`, a
        # class or an import of it, or a parameter, then `except E as name`) stays a plain name,
        # so reading it after the handler would be an `UnboundLocalError`. As in Chameleon, the
        # scope's value is bound in its place, if there is one: the name then reads as it does
        # after a handler whose name was not bound. When the handler didn't run, it is bound still.
        outer, self.unbound = self.unbound, []
        try:
            node.body = self.statements(node.body)
            node.handlers = [self.visit(handler) for handler in node.handlers]
            names = self.unbound
        finally:
            self.unbound = outer
        node.orelse = self.statements(node.orelse)
        # First thing in the `finally`, which runs after the handler has unbound the name.
        node.finalbody = [self.rebind(name) for name in names] + self.statements(node.finalbody)
        return node

    visit_TryStar = visit_Try

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.AST:
        # `except E as name`: a plain name inside the handler only, as Python unbinds it when
        # the handler ends (after it, the name is the scope's again). The type is evaluated
        # before the name is bound: in `except E as E` it is the scope's `E`.
        if node.type is not None:
            node.type = self.visit(node.type)
        name = node.name
        if name is not None and self.is_global(name) and not self.plain_global(name) and name not in BUILTINS:
            # Declared `global` in a class body or a method: the template's name, so the
            # scope's for the handler and unbound in it when the handler ends, as Python
            # unbinds the global.
            self.writes.add(name)

            def entry(ctx: ast.expr_context) -> ast.Subscript:
                return ast.Subscript(value=self.econtext(), slice=ast.Constant(name), ctx=ctx)

            bind: ast.stmt = ast.Assign(targets=[entry(ast.Store())], value=ast.Name(id=name, ctx=ast.Load()))
            clear: list[ast.stmt] = [
                ast.Assign(targets=[entry(ast.Store())], value=ast.Constant(None)),
                ast.Delete(targets=[entry(ast.Del())]),
            ]
            body = self.statements(node.body)
            node.body = [bind, ast.Try(body=body, handlers=[], orelse=[], finalbody=clear)]
            return node
        with self.plain(filter(None, [node.name])) as added:
            # Not a `nonlocal` local of a function around the handler: Python's own local,
            # unbound after the handler (Chameleon can't compile a `nonlocal`).
            local = any(node.name in names for names in self.function_locals)
            rebinds = node.name is not None and not added and not local and not self.in_class()
            if node.name is not None and rebinds and node.name not in self.unbound:
                self.unbound.append(node.name)
            node.body = self.statements(node.body)
        return node

    def rebind(self, name: str) -> ast.stmt:
        """``try: name`` / ``except NameError: name = <the scope's>``, and nothing if the scope
        has none."""
        skip: list[ast.stmt] = [ast.Pass()]
        value = cast('ast.expr', self.transform(ast.Name(id=name, ctx=ast.Load())))
        assign = ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=value)

        def handler(body: list[ast.stmt]) -> ast.ExceptHandler:
            return ast.ExceptHandler(type=ast.Name(id='NameError', ctx=ast.Load()), name=None, body=body)

        fallback = ast.Try(body=[assign], handlers=[handler(skip)], orelse=[], finalbody=[])
        read: list[ast.stmt] = [ast.Expr(value=ast.Name(id=name, ctx=ast.Load()))]
        return ast.Try(body=read, handlers=[handler([fallback])], orelse=[], finalbody=[])


# Free-threaded CPython interns (so makes immortal) every `str` constant of a code object.
INTERN_STR = bool(sysconfig.get_config_var('Py_GIL_DISABLED'))
# In a template's constant cache: its `str` constants are interned (see `constant`).
INTERN = object()


def constant(cache: dict[Any, Any], value: Any) -> Any:
    """The template's one object for this constant. Chameleon compiles a template into one
    module, whose compiler merges equal constants (a tuple's items too), so `${x is 1.5}` and
    a `1.5` elsewhere in the template are the same object.

    In a template read from a file (`INTERN` in `cache`, set on free-threaded builds) a `str`
    is interned, as CPython interns a code object's: immortal, so threads rendering the
    template share no reference count for it. Not in a template made from a string, which
    may be generated per request: its constants would never be freed."""
    if type(value) is tuple:
        value = tuple(constant(cache, v) for v in value)
    elif type(value) is str and INTERN in cache:
        value = sys.intern(value)
    return cache.setdefault(constant_key(value), value)


def constant_key(value: Any) -> Any:
    """CPython's `_PyCode_ConstantKey`, for the constants `ast.parse` produces: equal values
    of the same type are one constant (`0.0` and `-0.0` are not)."""
    if isinstance(value, (float, complex)):
        return (type(value), repr(value))
    if isinstance(value, tuple):
        return (tuple, tuple(constant_key(v) for v in value))
    return (type(value), value)


NO_OPS = frozenset({'RESUME', 'NOP', 'CACHE'})


def fold(cache: dict[Any, Any], node: ast.expr) -> tuple[bool, Any]:
    """Whether the running CPython's compiler folds ``node`` (an operation on constants) into
    one constant, and that constant (from the template's cache). The code is compiled, never
    run, so ``10 ** 10 ** 10`` or ``1 / 0`` (which CPython leaves unfolded) cost nothing; the
    folding rules and size limits are therefore exactly this interpreter's."""
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        code = compile(ast.Expression(body=node), '<fold>', 'eval')
    ops = [i for i in dis.get_instructions(code) if i.opname not in NO_OPS]
    names = [op.opname for op in ops]
    # 3.12 and 3.13 have one instruction for it.
    if names in (['LOAD_CONST', 'RETURN_VALUE'], ['LOAD_SMALL_INT', 'RETURN_VALUE'], ['RETURN_CONST']):
        return True, constant(cache, ops[0].argval)
    return False, None


class ConstantKeeper(ast.NodeTransformer):
    def __init__(self, cache: dict[Any, Any]) -> None:
        self.cache = cache

    def visit_Constant(self, node: ast.Constant) -> ast.Constant:
        node.value = constant(self.cache, node.value)
        return node
