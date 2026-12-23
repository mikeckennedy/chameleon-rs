# Ported in part from Chameleon's src/chameleon/astutil.py (NameLookupRewriteVisitor's
# `visit_match_case`), modified: patterns read the template's scope too, also in a class.
"""The ``match`` statement in a template's Python code, which Chameleon can't compile where a
pattern names something of the scope."""

from __future__ import annotations

import ast
from typing import cast

from chameleon_rs._names import BUILTINS, NameRewriter, own_global, own_globals
from chameleon_rs._scan import captures

# The plain name a `match` statement's patterns read the scope's names through (see
# `MatchRewriter.visit_Match`). Ours (`_names.is_ours`), and not mangled in a class: it ends in `__`.
SCOPE_NAMES = '__rs_names__'
# Its attribute for the names of the class body trying the pattern. No scope name can be this
# one: a name starting with `__` is never looked up in the scope.
CLASS_NAMES = '__rs_class__'


class MatchRewriter(NameRewriter):
    """Rewrites ``match`` statements and their patterns."""

    def visit_Match(self, node: ast.Match) -> ast.AST | list[ast.stmt]:
        # A class or value in a pattern must be a dotted name, so one that is the scope's
        # (`case Point(x=a)`, `Point` from the render data) can't be the lookup every other
        # read becomes: `SyntaxError`, in Chameleon too. It is read as an attribute of an
        # object that looks names up in the scope, made just before the `match`.
        before = self.scope_names
        self.scope_names = False
        try:
            node = cast('ast.Match', self.generic_visit(node))
            used = self.scope_names
        finally:
            self.scope_names = before
        if not used:
            return node
        names = ast.Call(func=own_global('__rs_names_of', self.in_class()), args=[self.econtext()], keywords=[])
        target: ast.expr = ast.Name(id=SCOPE_NAMES, ctx=ast.Store())
        if self.code_block:
            # A global of the render's namespace, wherever the `match` is: an assignment
            # would make it an attribute of a class, or a local of a function that a `match`
            # in a class inside that function then reads unbound.
            target = ast.Subscript(value=own_globals(), slice=ast.Constant(SCOPE_NAMES), ctx=ast.Store())
        return [ast.Assign(targets=[target], value=names), node]

    def visit_MatchClass(self, node: ast.MatchClass) -> ast.AST:
        node.cls = self.dotted(node.cls)
        node.patterns = [self.visit(pattern) for pattern in node.patterns]
        node.kwd_patterns = [self.visit(pattern) for pattern in node.kwd_patterns]
        return node

    def visit_MatchValue(self, node: ast.MatchValue) -> ast.AST:
        node.value = self.dotted(node.value) if isinstance(node.value, ast.Attribute) else self.visit(node.value)
        return node

    def dotted(self, node: ast.expr) -> ast.expr:
        """A dotted name of a pattern, its first name read from the scope if it is the scope's."""
        if isinstance(node, ast.Attribute):
            node.value = self.dotted(node.value)
            return node
        if not isinstance(node, ast.Name):
            return cast('ast.expr', self.visit(node))
        # A name the class body binds is read as any other read of it is (see `visit_Name`):
        # the class's if bound by then, and otherwise what it is outside the class.
        visited = self.outside(node.id) if self.class_name(node.id) else self.lookup(node)
        if isinstance(visited, ast.Name):
            return visited
        bound = self.class_read(node) and not self.is_global(node.id)
        self.scope_names = True
        names: ast.expr = ast.Name(id=SCOPE_NAMES, ctx=ast.Load())
        if bound:
            names = ast.Attribute(value=names, attr=CLASS_NAMES, ctx=ast.Load())
        return ast.Attribute(value=names, attr=node.id, ctx=ast.Load())

    def visit_match_case(self, node: ast.match_case) -> ast.AST:
        # A pattern's captures (`case [a, *rest]`, `case int() as n`) can't be stores in the
        # scope, so they are plain names in the guard and stored in the scope first thing in
        # the body: assigned names, as a `for` target or a `with ... as` is. As in Chameleon,
        # one named like a builtin is stored too (`case {"id": id}`), and a case whose guard is
        # false stores nothing. In a class, whose code is Python's, a pattern that matches binds
        # its captures whatever its guard then says.
        names = list(dict.fromkeys(captures(node.pattern)))
        node.pattern = self.visit(node.pattern)
        if node.guard is not None:
            with self.plain(names):
                node.guard = self.visit(node.guard)
        stores: list[ast.stmt] = []
        scoped: list[str] = []
        for name in names:
            target: ast.AST
            if name in BUILTINS and not self.in_class() and name not in self.scopes[-1]:
                self.writes.add(name)
                target = ast.Subscript(value=self.econtext(), slice=ast.Constant(name), ctx=ast.Store())
            else:
                target = self.visit_Name(ast.Name(id=name, ctx=ast.Store()))
            if isinstance(target, ast.Subscript):
                scoped.append(name)
                stores.append(ast.Assign(targets=[target], value=ast.Name(id=name, ctx=ast.Load())))

        def store(name: str) -> ast.expr:
            setitem = ast.Attribute(value=self.econtext(), attr='__setitem__', ctx=ast.Load())
            return ast.Call(func=setitem, args=[ast.Constant(name), ast.Name(id=name, ctx=ast.Load())], keywords=[])

        if node.guard is not None and scoped and self.in_class():
            # So with a guard they are stored before it is tested, and the ones the guard itself
            # rebinds (`case a if (a := 2)`) again after: `(store, ..., guard, store, ...)`,
            # of which the guard is the value.
            stores = []
            walruses = (n.target for n in ast.walk(node.guard) if isinstance(n, ast.NamedExpr))
            rebound_names = {target.id for target in walruses if isinstance(target, ast.Name)}
            early = [store(name) for name in scoped]
            late = [store(name) for name in scoped if name in rebound_names]
            checked = ast.Tuple(elts=[*early, node.guard, *late], ctx=ast.Load())
            node.guard = ast.Subscript(value=checked, slice=ast.Constant(len(early)), ctx=ast.Load())
        node.body = stores + self.statements(node.body)
        return node
