# Ported from Chameleon's src/chameleon/compiler.py (NameTransform), astutil.py
# (NameLookupRewriteVisitor, ItemLookupOnAttributeErrorVisitor) and tales.py
# (transform_attribute), modified: the scope is an argument of the compiled code (`econtext`), and
# in a class the names are Python's.
"""How a name in a template's Python code is read and stored: as a plain Python name, or in the
template's scope (``econtext``)."""

from __future__ import annotations

import ast
import builtins
import contextlib
from collections.abc import Callable, Generator, Iterable
from typing import Optional, cast

# Names the compiler keeps for itself; expressions see the render's own objects.
INTERNALS = frozenset({'econtext', 'rcontext'})

# Locals of every Chameleon render function, bound from the scope when it starts. Expressions
# read them as plain names (a comprehension may even rebind them locally).
DEFAULTS = {'translate': '__translate', 'decode': '__decode', 'on_error_handler': '__on_error_handler'}

BUILTINS = frozenset(builtins.__dict__)

# The builtins that see the locals of the frame calling them: in Chameleon's render function,
# what the code blocks defined. (`globals` sees the generated module's, which has none of it.)
FRAME_BUILTINS = frozenset({'locals', 'vars', 'dir', 'eval', 'exec'})

# What `default` is an alias of inside `i18n:target` (see `_rewrite.aliases_for`).
TARGET_LANGUAGE = 'target_language'

# The render's scope in the namespace code blocks run in, beside `econtext`: for a block that
# binds `econtext` itself (see `NameRewriter.econtext`).
ECONTEXT = '__rs_econtext__'


class NameRewriter(ast.NodeTransformer):
    """`NameLookupRewriteVisitor(NameTransform(...))` plus `transform_attribute`, recording
    the scope names the code reads and writes. This class has the state of the visit, the names,
    the attributes and the imports; `_rewrite.Rewriter` adds the code with names of its own
    (functions, classes, ...), and `_match.MatchRewriter` the `match` statement."""

    def __init__(
        self,
        aliases: dict[str, str],
        template_builtins: Iterable[str] = (),
        own: Optional[Callable[[str], bool]] = None,
        local_names: Optional[set[str]] = None,
        code_block: bool = False,
        attributes: bool = True,
    ) -> None:
        # Whether `obj.name` falls back to `obj['name']` (`transform_attribute`): a part of
        # Chameleon's `PythonExpr`, not of its compiler, so not done for a custom type's
        # statements (a type that wants it applies it itself, as `PythonExpr.translate` does).
        self.attributes = attributes
        # A `<?python ?>` block: Python's builtins are called directly, as in Chameleon, so
        # render data named `len` or `str` can't replace them there. Expressions look them up
        # in the scope first: `get('len', len)`.
        self.code_block = code_block
        # The outermost scope is the template's: names a code block defined (a `def`, a
        # `class`, an import) stay plain names in every expression compiled after it, up to the
        # end of its macro or slot fill.
        self.scopes: list[set[str]] = [local_names if local_names is not None else set()]
        # Whether the code reads such a name (it then runs in the render's namespace).
        self.uses_locals = False
        # Names our own generated code uses (the custom-type bridge), left alone.
        self.own = own or (lambda name: False)
        # Compile-time aliases (`default`, `attrs`): name to the parameter or global holding it.
        self.aliases = aliases
        self.template_builtins = frozenset(template_builtins)
        self.reads: set[str] = set()
        self.writes: set[str] = set()
        self.dynamic = False
        # The render-function locals the code uses (`translate`, ...).
        self.locals: set[str] = set()
        # The names bound in the body of each class being visited (see `visit_ClassDef`);
        # `None` while inside a function or lambda in it, which doesn't see them.
        self.class_names: list[Optional[set[str]]] = []
        # The names each function, lambda and class body being visited declares `global`,
        # innermost last.
        self.declared: list[set[str]] = []
        # Inside a function or a class: the template's plain names where the outermost one
        # around the code is defined. The scope there also holds the parameters, type
        # parameters and local functions of the functions and classes around the code, which
        # a name declared `global` is not (nor a name a class body reads before it binds it).
        self.template_names: Optional[set[str]] = None
        # Marks of rebound builtins (see `stored`) that outlive the function they were made in.
        self.kept: set[str] = set()
        # Whether a type parameter's bound is being visited (see `annotation_scope`).
        self.lazy = False
        # How many functions deep the code is, and the classes being defined outside every
        # function: their names, which the functions in them see (see `visit_ClassDef`).
        self.functions = 0
        self.defining: set[str] = set()
        # Whether a pattern of the `match` being visited reads a name from the scope.
        self.scope_names = False
        # How many comprehensions written in a class body the code is inside (see
        # `comprehension`).
        self.comprehensions = 0
        # Whether the code block binds `econtext` somewhere (see `econtext`).
        self.own_econtext = False
        # Inside a generator expression written in a class body: the classes being defined,
        # which it reads once they are bound if it runs later (see `lookup`).
        self.late: frozenset[str] = frozenset()
        # The names of each function being visited that `nonlocal` makes its plain locals.
        self.function_locals: list[set[str]] = []
        # The names of the handlers of the `try` being visited that were plain names already
        # (see `visit_Try`).
        self.unbound: list[str] = []

    def visit_Name(self, node: ast.Name) -> ast.AST:
        if not self.class_name(node.id):
            visited = self.lookup(node)
            declared = self.is_global(node.id)
            if declared and isinstance(node.ctx, ast.Del) and not isinstance(visited, ast.Name):
                # `del` of a name a class body or a method declares `global`: the template's,
                # where its assignment to it went (outside a class Chameleon can't compile one).
                return ast.Subscript(value=self.econtext(), slice=ast.Constant(node.id), ctx=ast.Del())
            if self.class_read(node) and not declared and not isinstance(visited, ast.Name):
                # A name the body doesn't bind may be in the class's namespace all the same
                # (`locals()['label'] = ...`, a metaclass's `__prepare__`): Python looks there
                # first for every name a class body reads.
                return self.class_first(node, visited)
            return visited
        if not isinstance(node.ctx, ast.Load) or self.lazy:
            return node
        # A class body reads its own name if it is bound by then, and otherwise what the name
        # is outside the class (`b = a` before `a = 1`, after `del a`, or with the assignment
        # in a branch not taken): the template's.
        outside = self.outside(node.id)
        if isinstance(outside, ast.Name):
            # A plain name there too: Python looks in the class, the globals, the builtins.
            return node
        return self.class_first(node, outside)

    def class_name(self, name: str) -> bool:
        """Whether ``name`` is one the class body being visited binds."""
        return bool(self.class_names) and (names := self.class_names[-1]) is not None and name in names

    def class_read(self, node: ast.Name) -> bool:
        """Whether ``node`` is a read in a class body of a name Python looks up in the class's
        namespace first. Not one starting with `__`, which is mangled there and never the
        scope's."""
        return (
            self.in_class_body() and isinstance(node.ctx, ast.Load) and not self.lazy and not node.id.startswith('__')
        )

    def class_first(self, node: ast.Name, outside: ast.AST) -> ast.AST:
        """``node`` if the class body has it by then, and otherwise ``outside``."""
        bound = ast.Call(func=ast.Name(id='__rs_locals__', ctx=ast.Load()), args=[], keywords=[])
        test = ast.Compare(left=ast.Constant(node.id), ops=[ast.In()], comparators=[bound])
        return ast.IfExp(test=test, body=node, orelse=cast('ast.expr', outside))

    def outside(self, name: str) -> ast.AST:
        """A read of ``name``, which the class body being visited binds, as it is outside the
        class: the template's, as Python looks in the class, the globals and the builtins.
        Never a type parameter, a parameter or a local of what is around the class
        (`class Box[a]: x = a; a = 1` and `def f(a): class C: x = a; a = 1` read the
        template's `a`)."""
        node = ast.Name(id=name, ctx=ast.Load())
        return node if self.plain_global(name) else self.transform(node)

    def lookup(self, node: ast.Name) -> ast.AST:
        plain = self.plain_global(node.id) if self.is_global(node.id) else node.id in self.scopes[-1]
        if plain:
            if len(self.scopes) == 1:
                self.uses_locals = True
            return node
        if node.id in self.late and isinstance(node.ctx, ast.Load):
            # The class, a name of the namespace once its statement has run; until then what
            # the name is outside it.
            bound = ast.Compare(left=ast.Constant(node.id), ops=[ast.In()], comparators=[own_globals()])
            value = ast.Subscript(value=own_globals(), slice=ast.Constant(node.id), ctx=ast.Load())
            return ast.IfExp(test=bound, body=value, orelse=cast('ast.expr', self.transform(node)))
        return self.transform(node)

    def transform(self, node: ast.Name) -> ast.AST:
        name = node.id
        if name.startswith('__'):
            # Left alone: a parameter of the render function if it is a template builtin.
            if name in self.template_builtins and isinstance(node.ctx, ast.Load):
                return tpl_entry(name, self.in_class())
            if is_ours(name) and not self.own(name) and isinstance(node.ctx, ast.Load):
                error = own_global('__rs_name_error', self.in_class())
                return ast.Call(func=error, args=[ast.Constant(name)], keywords=[])
            return node
        if name in INTERNALS:
            if isinstance(node.ctx, ast.Load):
                self.dynamic = True
            return node
        if name in DEFAULTS:
            self.locals.add(name)
            self.reads.add(DEFAULTS[name])
            return node
        if self.code_block and name in BUILTINS:
            # Loaded or bound as a plain name, a local of Chameleon's render function. Bound,
            # it is marked for the expressions after it (see `rebound`): not a scope name,
            # which a `def`, a parameter or an import makes (those stay plain names).
            if isinstance(node.ctx, ast.Store):
                self.scopes[-1].add(rebound(name))
                if self.declared and name in self.declared[-1]:
                    # The namespace's, for the rest of the template (see `stored`).
                    self.scopes[0].add(rebound(name))
                    self.kept.add(rebound(name))
            return node
        if isinstance(node.ctx, ast.Store):
            self.writes.add(name)
            return ast.Subscript(value=self.econtext(), slice=ast.Constant(name), ctx=ast.Store())
        if name in self.aliases:
            alias = self.aliases[name]
            if alias == TARGET_LANGUAGE:
                # `i18n:target`'s `default`: `Alias(["default"], "target_language")`, an
                # ordinary name lookup.
                return self.transform(ast.Name(id='target_language', ctx=ast.Load()))
            return ast.Name(id=alias, ctx=ast.Load())
        self.reads.add(name)
        get = ast.Attribute(value=self.econtext(), attr='get', ctx=ast.Load())
        if name in self.template_builtins:
            return ast.Call(func=get, args=[ast.Constant(name), tpl_entry(name, self.in_class())], keywords=[])
        if name in BUILTINS and rebound(name) in self.scopes[0]:
            # A builtin a code block assigned: still `get(name, name)`, its fallback that
            # render-local value (the expression runs in the code blocks' namespace).
            self.uses_locals = True
            return ast.Call(func=get, args=[ast.Constant(name), node], keywords=[])
        if name in BUILTINS:
            if name in FRAME_BUILTINS and self.scopes[0] and len(self.scopes) == 1:
                # `eval('f()')`, `'f' in locals()` after a code block that defined `f`: a
                # local of Chameleon's render function, which these see. Here a name of the
                # render's namespace, so the expression runs in it. (Not in a lambda, whose
                # frame has no such local.)
                self.uses_locals = True
            return ast.Call(func=get, args=[ast.Constant(name), ast.Name(id=name, ctx=ast.Load())], keywords=[])
        get_name = ast.Attribute(value=self.econtext(), attr='get_name', ctx=ast.Load())
        return ast.Call(func=get_name, args=[ast.Constant(name)], keywords=[])

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        if not self.attributes:
            return self.generic_visit(node)
        return ast.Call(
            func=own_global('__lookup_attr', self.in_class()),
            args=[self.visit(node.value), ast.Constant(node.attr)],
            keywords=[],
        )

    def econtext(self) -> ast.expr:
        """The scope, for a lookup or a store. Where a code block may have an `econtext` of its
        own, the render's is read from its namespace, under a name of ours that an assignment
        in the block doesn't replace: otherwise `class C: econtext = 1; v = a` would call
        `get_name` on `1`. (Chameleon's generated code looks names up through a function bound
        beforehand.) That is anywhere in a class body, whose namespace may hold one the code
        never names (`locals()['econtext'] = 1`), and anywhere in a block that binds the name
        at all (`econtext = 1`, `for econtext in ...`, a parameter)."""
        if self.code_block and (self.own_econtext or self.in_class_body() or 'econtext' in self.scopes[-1]):
            return ast.Subscript(value=own_globals(), slice=ast.Constant(ECONTEXT), ctx=ast.Load())
        return econtext_name()

    def visit_arg(self, node: ast.arg) -> ast.arg:
        self.scopes[-1].add(node.arg)
        return node

    def visit_alias(self, node: ast.alias) -> ast.AST:
        # `import os.path` binds `os` (Chameleon records `os.path`, which is no name: reading
        # `os` afterwards is a `NameError` there). In a class body the name is the class's.
        self.bind(node.asname if node.asname is not None else node.name.split('.')[0])
        return self.generic_visit(node)

    def imported(self, node: ast.Import | ast.ImportFrom) -> ast.AST | list[ast.stmt]:
        self.generic_visit(node)
        return self.stored(node, [alias.asname or alias.name.split('.')[0] for alias in node.names])

    visit_Import = imported
    visit_ImportFrom = imported

    def bind(self, name: str) -> bool:
        """A `def`, a `class` or an import makes ``name`` a plain name of the template, and
        this returns whether it did. Not in a class body, where the name is the class's, nor
        for a name declared `global` inside a class (see `stored`)."""
        if self.in_class_body() or self.is_global(name):
            return False
        self.scopes[-1].add(name)
        return True

    def stored(self, node: ast.stmt, names: Iterable[str]) -> ast.AST | list[ast.stmt]:
        """``node``, a `def`, a `class` or an import, followed by a store in the scope of each
        of the ``names`` it binds that is declared `global` here: where an assignment to such
        a name goes, and where the rest of the template reads it. Only once the statement
        has run, so one in a method never called, or in a branch not taken, changes nothing."""
        stores: list[ast.stmt] = []
        for name in names:
            if self.code_block and name in BUILTINS and self.declared and name in self.declared[-1]:
                # A builtin: a plain name of the render's namespace, marked for the
                # expressions after it as an assignment to one is (see `rebound`).
                self.scopes[0].add(rebound(name))
                self.kept.add(rebound(name))
            elif self.is_global(name) and not self.plain_global(name):
                self.writes.add(name)
                target = ast.Subscript(value=self.econtext(), slice=ast.Constant(name), ctx=ast.Store())
                stores.append(ast.Assign(targets=[target], value=ast.Name(id=name, ctx=ast.Load())))
        return [node, *stores] if stores else node

    def is_global(self, name: str) -> bool:
        """Whether the code is inside a class, in a function or class body that declares
        ``name`` `global`: the template's name, as in Python. (Outside a class a function's
        names are Chameleon's, which has no such rule.)"""
        return self.in_class() and bool(self.declared) and name in self.declared[-1]

    def plain_global(self, name: str) -> bool:
        """Whether ``name``, read as a global here (declared `global`, or a class body's own
        name not bound yet), is a plain name of the template. So is a class being defined
        outside every function, for code that runs once it is bound: a function in it, a
        bound or a `type` statement's value."""
        names = self.scopes[0] if self.template_names is None else self.template_names
        return name in names or ((self.functions > 0 or self.lazy) and name in self.defining)

    def in_class_body(self) -> bool:
        return bool(self.class_names) and self.class_names[-1] is not None

    def in_class(self) -> bool:
        """Whether the code is anywhere inside a class, its methods included: where Python
        mangles names (see `own_global`). A lambda or a function alone is not a class: `__rs_tpl`
        must stay a plain name there, as a compiled expression has it as a parameter, which
        `globals()` doesn't have."""
        return any(names is not None for names in self.class_names)

    @contextlib.contextmanager
    def plain(self, names: Iterable[str]) -> Generator[list[str]]:
        """``names`` as plain names of the current scope, for the code visited inside. Gives
        the ones that weren't already."""
        scope = self.scopes[-1]
        added = [name for name in names if name not in scope]
        scope.update(added)
        try:
            yield added
        finally:
            scope.difference_update(added)

    def statements(self, body: list[ast.stmt]) -> list[ast.stmt]:
        """``body``, each statement visited (one may become several)."""
        out: list[ast.stmt] = []
        for statement in body:
            visited = self.visit(statement)
            out.extend(visited if isinstance(visited, list) else [visited])
        return out


def is_ours(name: str) -> bool:
    """A name of the compiled function itself (parameters, globals): Chameleon's generated
    code has none of these, so an expression naming one gets a `NameError`, as there."""
    return name.startswith('__rs_') or name == '__lookup_attr'


def rebound(name: str) -> str:
    """The template scope's entry for a builtin a code block assigned (``len = 5``): never a
    Python name (`=`), so it doesn't make ``len`` a plain scope name, as a ``def`` does."""
    return f'{name}='


def econtext_name() -> ast.Name:
    return ast.Name(id='econtext', ctx=ast.Load())


def own_global(name: str, in_class: bool) -> ast.expr:
    """One of the generated code's own globals (`__rs_tpl`, ...). Inside a class Python mangles a
    name with two leading underscores (`_C__rs_tpl`), so there it is read from the globals:
    through `__rs_globals__`, which isn't mangled (it ends in `__`) and which a class attribute
    named `globals` doesn't hide."""
    if not in_class:
        return ast.Name(id=name, ctx=ast.Load())
    return ast.Subscript(value=own_globals(), slice=ast.Constant(name), ctx=ast.Load())


def own_globals() -> ast.expr:
    return ast.Call(func=ast.Name(id='__rs_globals__', ctx=ast.Load()), args=[], keywords=[])


def tpl_entry(name: str, in_class: bool = False) -> ast.Subscript:
    return ast.Subscript(value=own_global('__rs_tpl', in_class), slice=ast.Constant(name), ctx=ast.Load())
