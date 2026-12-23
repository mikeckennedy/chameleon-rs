"""What a template's Python code binds, declares and yields, found by walking its tree."""

from __future__ import annotations

import ast
from collections.abc import Iterator

# The nodes with a scope of their own.
NESTED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def yields(node: ast.AST) -> bool:
    """Whether code makes the function it is part of a generator: a ``yield`` (or ``yield
    from``) outside nested functions, lambdas and classes (in a comprehension, only the first
    iterable is evaluated by the enclosing function). Chameleon inlines expressions and code
    blocks into a render function, which then renders nothing at all."""
    # A loop, not recursion: a tree can be nested thousands deep.
    pending = [node]
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return True
        if isinstance(node, NESTED):
            continue
        if isinstance(node, COMPREHENSIONS):
            pending.append(node.generators[0].iter)
        else:
            pending.extend(ast.iter_child_nodes(node))
    return False


def names_bound(body: list[ast.stmt], class_body: bool = False) -> tuple[set[str], set[str]]:
    """Names the statements bind at their own level (not inside a nested function, class,
    lambda or comprehension), and the names they declare ``global``.

    For a ``class_body``, all that makes a name the class's: also a ``match`` capture, an
    ``except ... as`` name, and a walrus in what a nested function, lambda or class evaluates in the body
    (decorators, defaults, bases). A name the body declares ``global`` is not the class's."""
    names: set[str] = set()
    global_names: set[str] = set()
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.alias):
            names.add(node.asname or node.name.split('.')[0])
        elif class_body and isinstance(node, ast.match_case):
            names.update(captures(node.pattern))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Del):
            names.add(node.id)
        elif class_body and isinstance(node, ast.ExceptHandler) and node.name is not None:
            names.add(node.name)
        elif isinstance(node, ast.Global):
            global_names.update(node.names)
        if not isinstance(node, (*NESTED, *COMPREHENSIONS)):
            stack.extend(ast.iter_child_nodes(node))
        elif class_body:
            stack.extend(evaluated_at_definition(node))
    return names, global_names


def evaluated_at_definition(node: ast.AST) -> list[ast.expr]:
    """What a function, a lambda or a class evaluates where it is defined."""
    out: list[ast.expr] = []
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        out += node.decorator_list
    if isinstance(node, ast.ClassDef):
        out += node.bases
        out += [keyword.value for keyword in node.keywords]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        out += node.args.defaults
        out += [default for default in node.args.kw_defaults if default is not None]
    return out


def nonlocal_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """The names that are plain locals of the function ``node`` for a ``nonlocal``: the ones
    it declares so itself, and the ones it binds that a function or class inside it does."""
    inner = {name for n in ast.walk(node) if isinstance(n, ast.Nonlocal) for name in n.names}
    if not inner:
        return inner
    bound = names_bound(node.body)[0] | {arg.arg for arg in all_parameters(node.args)}
    # Also what a statement-level scan for stores misses: a `match` capture, a `del`, and a
    # walrus in a comprehension, which binds its target in the function around it.
    stack: list[ast.AST] = list(node.body)
    while stack:
        child = stack.pop()
        if isinstance(child, ast.match_case):
            bound.update(captures(child.pattern))
        elif isinstance(child, ast.NamedExpr):
            bound.add(child.target.id)
        elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Del):
            bound.add(child.id)
        if not isinstance(child, NESTED):
            stack.extend(ast.iter_child_nodes(child))
    return declared_nonlocal(node.body) | (inner & bound)


def declared_nonlocal(body: list[ast.stmt]) -> set[str]:
    """The names the statements declare ``nonlocal`` at their own level."""
    names: set[str] = set()
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Nonlocal):
            names.update(node.names)
        elif not isinstance(node, NESTED):
            stack.extend(ast.iter_child_nodes(node))
    return names


def all_parameters(args: ast.arguments) -> list[ast.arg]:
    params = (*args.posonlyargs, *args.args, args.vararg, *args.kwonlyargs, args.kwarg)
    return [arg for arg in params if arg is not None]


def binds_name(tree: ast.AST, name: str) -> bool:
    """Whether code anywhere in ``tree`` binds ``name``, in whatever scope and way."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            bound = None if isinstance(node.ctx, ast.Load) else node.id
        elif isinstance(node, ast.arg):
            bound = node.arg
        elif isinstance(node, ast.alias):
            bound = node.asname or node.name.split('.')[0]
        elif isinstance(node, ast.MatchMapping):
            bound = node.rest
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound = name if name in node.names else None
        else:
            # A function, a class, a handler, a capture, a type parameter.
            bound = getattr(node, 'name', None)
        if bound == name:
            return True
    return False


def type_parameter_names(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.TypeAlias) -> list[str]:
    """The names of the type parameters of ``node`` (`T`, `*Ts`, `**P`)."""
    kinds = (ast.TypeVar, ast.TypeVarTuple, ast.ParamSpec)
    return [param.name for param in node.type_params if isinstance(param, kinds)]


def captures(pattern: ast.pattern) -> Iterator[str]:
    """The names a ``match`` pattern binds, in order."""
    for node in ast.walk(pattern):
        name = node.rest if isinstance(node, ast.MatchMapping) else getattr(node, 'name', None)
        if isinstance(node, (ast.MatchAs, ast.MatchStar, ast.MatchMapping)) and name is not None:
            yield name
