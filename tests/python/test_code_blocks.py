"""`<?python ?>` code blocks: which names they bind and shadow, for how long, and who sees them.
Compared with the reference Chameleon, or with plain Python where Chameleon doesn't scope names as
Python does."""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import Any, Optional

import chameleon
import chameleon_rs
import pytest
from chameleon_rs._rewrite import Rewriter
from outcomes import brief_outcome


@pytest.mark.parametrize(
    'source',
    [
        '<?python\ntry:\n    x = 1\nexcept Exception as err:\n    x = 2\n?>${x}',
        '<?python\ntry:\n    1 / 0\nexcept Exception as err:\n    x = 2\n?>${x} ${err}',
        '<?python\nmatch 5:\n    case 5:\n        y = "five"\n    case _:\n        y = "other"\n?>${y}',
        '<?python\nmatch 5:\n    case int() as n:\n        y = 1\n?>${y}',
    ],
)
def test_code_blocks_chameleon_renders_are_unchanged(source: str) -> None:
    data = {'err': 'data'}
    assert chameleon_rs.PageTemplate(source)(**data) == chameleon.PageTemplate(source)(**data)


# -- Builtins --------------------------------------------------------------------------------


def hijack(*args: Any, **kwargs: Any) -> str:
    return 'HIJACK'


CODE_BLOCK_BUILTINS = [
    ('<div><?python y = len("abc") ?>${y}</div>', {'len': hijack}),
    ('<?python def f(a): return len(a) ?>${python: f("abc")}', {'len': hijack}),
    ('<?python y = [str(i) for i in [1]] ?>${y}', {'str': hijack}),
    ('<?python y = (lambda s: sorted(s))([2, 1]) ?>${y}', {'sorted': hijack}),
    ('<?python y = isinstance(1, int) ?>${y}', {'isinstance': hijack, 'int': str}),
    ('<div>${len("abc")}</div>', {'len': hijack}),
    ('<?python len = 5 ?>${len}<?python y = len("ab") ?>${y}', {}),
    ('<?python len = 5 ?>${len}', {}),
    ('<?python len = 5 ?>${len is not None}', {'len': hijack}),
    ('<?python len = 5 ?><p tal:content="python: len + 1"/>', {}),
    # A `def` or an import named like a builtin stays the template's own, whatever render data has
    # that name.
    ('<?python\ndef filter(seq):\n    return [i for i in seq if i]\n?>${filter([0, 1])}', {'filter': 'x'}),
    ('<?python def id(x): return "T" ?>${id(1)}', {'id': hijack}),
    ('<div metal:define-macro="m"><?python def id(x): return "T" ?>${id(1)}</div>', {'id': hijack}),
    ('<?python def f(max): return 1 ?>${max(1, 2)}', {'max': hijack}),
    ('<?python import os as len ?>${len is not None}', {'len': hijack}),
    ('<?python len = 5 ?><?python def len(x): return "D" ?>${len(1)}', {'len': hijack}),
]


@pytest.mark.parametrize(('source', 'data'), CODE_BLOCK_BUILTINS)
def test_render_data_cannot_replace_builtins_in_code_blocks(source: str, data: dict[str, Any]) -> None:
    # Security: Chameleon's code blocks call builtins directly; only expressions look them up in
    # the scope first (`get('len', len)`). Render data named `len` must not reach a block.
    got = brief_outcome(chameleon_rs.PageTemplate, source, **data)
    assert got == brief_outcome(chameleon.PageTemplate, source, **data)
    # `max` was a parameter: its function's own, so the expression looks `max` up as usual.
    assert 'HIJACK' not in got or '${len(' in source or '${max(' in source


def test_a_builtin_assigned_as_a_global_in_a_method_is_rebound() -> None:
    # Like `global len` with `def len` in a method.
    source = (
        '<?python\nclass C:\n    def m(self):\n        global len\n        len = lambda xs: 999\nC().m()\n?>${len([1])}'
    )
    assert chameleon_rs.PageTemplate(source)() == '999'


@pytest.mark.parametrize(
    'source',
    [
        '<?python\ndef f(template):\n    return template\n?>${template is not None}|${f(3)}',
        '<?python\ndef f(nothing):\n    return 1\n?><b tal:content="nothing">x</b>',
        '<?python\ndef f(macros):\n    return 1\n?>${macros is not None}',
        (
            '<?python\ndef f(template):\n    return 1\n?><i metal:define-macro="m">${template is not None}</i>'
            '<x metal:use-macro="template.macros.m"/>'
        ),
    ],
)
def test_a_parameter_named_like_a_template_builtin_leaves_the_builtin(source: str) -> None:
    # A parameter is its function's own: outside it, the name is still the template builtin.
    assert chameleon_rs.PageTemplate(source)() == chameleon.PageTemplate(source)()


def test_a_parameter_named_econtext_does_not_hide_the_scope() -> None:
    source = '<?python\ndef f(econtext):\n    return (a, econtext)\nv = f(1)\n?>${v}'
    assert chameleon_rs.PageTemplate(source)(a=100) == chameleon.PageTemplate(source)(a=100)


# -- Names bound without an assignment -------------------------------------------------------


class ShapeClass:
    __match_args__ = ('x',)
    KIND = 'k'

    def __init__(self, x: int) -> None:
        self.x = x


class ShapeNames:
    Shape = ShapeClass


CODE_BLOCK_BINDINGS = [
    ('<?python\ntry:\n    1 / 0\nexcept Exception as err:\n    x = str(err)\n?>${x}', {}, 'division by zero'),
    # After the handler the name is unbound, as in Python: the scope's again.
    (
        '<?python\ntry:\n    1 / 0\nexcept Exception as err:\n    x = type(err)\n?>${x.__name__} ${err}',
        {'err': 'data'},
        'ZeroDivisionError data',
    ),
    ('<?python\ntry:\n    1 / 0\nexcept* ZeroDivisionError as group:\n    x = len(group.exceptions)\n?>${x}', {}, '1'),
    (
        '<?python\nclass Greeter:\n    def hello(self, name):\n        return "hi " + name\n?>${Greeter().hello("a")}',
        {},
        'hi a',
    ),
    ('<?python\nasync def later():\n    return 1\n?>${later.__name__}', {}, 'later'),
    (
        '<?python\nmatch [1, 2, 3]:\n    case [a, *rest]:\n        y = a + len(rest)\n?>${y} ${a} ${rest}',
        {},
        '3 1 [2, 3]',
    ),
    ('<?python\nmatch 5:\n    case int() as n if n > 3:\n        y = n + 1\n?>${y} ${n}', {}, '6 5'),
    (
        '<?python\nmatch {"k": 1, "z": 2}:\n    case {"k": v, **others}:\n        pass\n?>${v} ${others}',
        {},
        "1 {'z': 2}",
    ),
    ('<?python class C: pass ?>${C.__name__ | 7}', {}, 'C'),
    # A class body is Python's: its assignments are the class's attributes (in Chameleon they
    # are stored in the template scope: `${v}` is 3 there, and `C.v` an `AttributeError`).
    ('<?python\nclass C:\n    v = 3\n    w = v + 1\n?>${C.v} ${C.w} ${v | "no v"}', {}, '3 4 no v'),
    (
        '<?python\nfrom dataclasses import dataclass\n@dataclass\nclass P:\n    x: int\n    y: int = 2\n?>${P(1)}',
        {},
        'P(x=1, y=2)',
    ),
    # A method doesn't see the class's names, and what it assigns is the template's, as in a `def`.
    (
        '<?python\nclass C:\n    v = 3\n    def m(self):\n        seen = v\n        return self.v + seen\n?>${C().m()} ${seen}',
        {'v': 10},
        '13 10',
    ),
    ('<?python\nclass C:\n    def m(self):\n        return 1\n?>${m | "no m"}', {}, 'no m'),
    ('<?python\nclass A:\n    class B:\n        v = 1\n    w = B.v + 1\n?>${A.B.v} ${A.w}', {}, '1 2'),
    (
        (
            '<?python\nclass C:\n    def __init__(self, n):\n        self.__n = n\n'
            '    def double(self):\n        return self.__n * 2\n?>${C(4).double()} ${C(1)._C__n}'
        ),
        {},
        '8 1',
    ),
    # A template builtin read in a method (the generated code's own names aren't mangled).
    ('<?python\nclass C:\n    def m(self):\n        return nothing is None\n?>${C().m()}', {}, 'True'),
    # `import a.b` binds `a` (Chameleon records `a.b`, so reading `os` is a `NameError` there).
    ('<?python import os.path ?>${os.path.basename("a/b")}', {}, 'b'),
    # An import in a class body is the class's: the name is still the scope's outside it.
    ('<?python\nclass C:\n    import os\n?>${os} ${C.os.sep}', {'os': 'data'}, 'data /'),
    # A class or value of a pattern that is the scope's (`SyntaxError` in Chameleon: a pattern
    # takes a dotted name, not the lookup a read is rewritten to), looked up when tried.
    ('<?python\nmatch p:\n    case Shape(x=a):\n        y = a\n?>${y}', {'p': ShapeClass(3), 'Shape': ShapeClass}, '3'),
    ('<?python\nmatch p:\n    case int():\n        y = 1\n    case Missing():\n        y = 2\n?>${y}', {'p': 5}, '1'),
    ('<?python\nmatch c:\n    case ns.Shape.KIND:\n        y = "kind"\n?>${y}', {'c': 'k', 'ns': ShapeNames}, 'kind'),
    # In a class body the capture is the class's, as any name bound there: not the scope's.
    (
        '<?python\nclass C:\n    match p:\n        case Shape(x=a):\n            found = a\n?>${C.found} ${C.a} ${a}',
        {'p': ShapeClass(3), 'Shape': ShapeClass, 'a': 'data'},
        '3 3 data',
    ),
    # Type parameters are visited like the rest of a `def` or `class` (a bound from the scope).
    (
        (
            '<?python\ndef f[T: Shape](a: T) -> T:\n    return a\nclass C[U: Shape]:\n    pass\n?>'
            '${f.__type_params__[0].__bound__.__name__} ${C.__type_params__[0].__bound__.__name__}'
        ),
        {'Shape': ShapeClass},
        'ShapeClass ShapeClass',
    ),
    # A case that doesn't match binds nothing: the name is still the scope's.
    (
        '<?python\nmatch 5:\n    case str() as n:\n        pass\n    case _:\n        pass\n?>${n}',
        {'n': 'data'},
        'data',
    ),
    # A capture assigned in the body is the scope's name, as any assignment.
    ('<?python\nmatch 5:\n    case n:\n        n = n * 2\n?>${n}', {}, '10'),
]


@pytest.mark.parametrize(('source', 'data', 'expected'), CODE_BLOCK_BINDINGS)
def test_code_block_names_bound_without_an_assignment(source: str, data: dict[str, Any], expected: str) -> None:
    # `except ... as`, `class`, `async def` and a `match` capture bind a name without an assignment:
    # reading it afterwards gives what the block bound.
    assert chameleon_rs.PageTemplate(source)(**data) == expected


BINDING_STATEMENTS = [
    ('class thing: pass', 'thing'),
    ('def thing(): pass', 'thing'),
    ('async def thing(): pass', 'thing'),
    ('import os as thing', 'os'),
]


@pytest.mark.parametrize(('statement', 'name'), BINDING_STATEMENTS)
def test_code_block_names_are_not_bound_in_another_macro(statement: str, name: str) -> None:
    # Each macro, and the main body, is a function of its own in Chameleon: what a code block binds
    # in one is not a name of the next.
    source = (
        f'<div metal:define-macro="first"><?python\n{statement}\n?>${{thing.__name__}}</div>'
        '<div metal:define-macro="second">${thing}</div>'
        '<div metal:use-macro="template.macros[\'first\']" />'
        '<div metal:use-macro="template.macros[\'second\']" />'
        '${thing}'
    )
    # Each macro is rendered where it is defined, and once more where it is used.
    expected = 2 * f'<div>{name}</div><div>data</div>' + 'data'
    assert chameleon_rs.PageTemplate(source)(thing='data') == expected


@pytest.mark.parametrize(('statement', 'name'), BINDING_STATEMENTS)
def test_code_block_exception_name_that_is_bound_already(statement: str, name: str) -> None:
    # A handler unbinds its name, also one that a `def`, a class or an import bound before: it is
    # the scope's name after the handler ran, and the earlier binding if it did not run.
    source = (
        f'<?python\n{statement}\ntry:\n    %s\nexcept ZeroDivisionError as thing:\n'
        '    seen = type(thing).__name__\n?>${seen} ${getattr(thing, "__name__", thing)}'
    )
    ran = chameleon_rs.PageTemplate(source % '1 / 0')
    assert ran(seen='-', thing='data') == 'ZeroDivisionError data'
    with pytest.raises(NameError):
        ran(seen='-')
    assert chameleon_rs.PageTemplate(source % 'pass')(seen='-', thing='data') == f'- {name}'


@pytest.mark.parametrize(
    ('block', 'expected'),
    [
        # Once per run of the handler: skipped, then run.
        (
            (
                'out = []\nfor n in (1, 0):\n    try:\n        1 / n\n    except ZeroDivisionError as thing:\n'
                '        pass\n    out.append(getattr(thing, "__name__", thing))\nres = out'
            ),
            "['thing', 'data']",
        ),
        # The `finally` of the statement reads the scope's name too, and its `else` the function.
        ('try:\n    1 / 0\nexcept ZeroDivisionError as thing:\n    pass\nfinally:\n    res = thing', 'data'),
        ('try:\n    pass\nexcept ZeroDivisionError as thing:\n    pass\nelse:\n    res = thing.__name__', 'thing'),
        (
            'try:\n    [][0]\nexcept ZeroDivisionError as thing:\n    pass\nexcept IndexError:\n    pass\nres = thing.__name__',
            'thing',
        ),
        (
            'try:\n    raise ExceptionGroup("g", [ValueError(1)])\nexcept* ValueError as thing:\n    pass\nres = thing',
            'data',
        ),
        # Inside a function, where the name is its local.
        (
            (
                'def f():\n    def thing(): pass\n    try:\n        1 / 0\n    except ZeroDivisionError as thing:\n'
                '        pass\n    return thing\nres = f()'
            ),
            'data',
        ),
    ],
)
def test_code_block_exception_name_is_rebound_on_every_path(block: str, expected: str) -> None:
    source = f'<?python\ndef thing(): pass\n{block}\n?>${{res}}'
    assert chameleon_rs.PageTemplate(source)(thing='data') == expected


# -- Class bodies and nested functions -------------------------------------------------------


class Point:
    __match_args__ = ('x',)

    def __init__(self, x: int) -> None:
        self.x = x


class Kind:
    A = 99


CLASS_DATA: dict[str, Any] = {
    'a': 100,
    'x': 99,
    'v': [3, 4],
    'items': [1, 2],
    'p': Point(5),
    'p2': Point(6),
    'Point': Point,
    'names': Point(42),
    'Kind': Kind,
    'Bound': int,
    'Fault': ZeroDivisionError,
    'deco': lambda function: function,
}


# Each sets `res`. The class's own names shadow render data of the same name (`a`, `x`, `items`).
CLASS_BODIES = [
    # A comprehension sees the class's names in its first iterable only.
    'class C:\n    a = 1\n    items = [10, 20]\n    b = [a + i for i in items]\nres = C.b',
    'class C:\n    a = 1\n    items = [10, 20]\n    b = {a + i for i in items}\nres = sorted(C.b)',
    'class C:\n    a = 1\n    items = [10, 20]\n    b = {i: a for i in items}\nres = C.b',
    'class C:\n    a = 1\n    items = [10, 20]\n    b = list(a + i for i in items)\nres = C.b',
    'class C:\n    a = 1\n    items = [10, 20]\n    b = [(i, j) for i in items for j in [a]]\nres = C.b',
    'class C:\n    a = 1\n    items = [10, 20]\n    b = [i for i in items if i > a]\nres = C.b',
    'class C:\n    items = [10, 20]\n    b = [[a + j for j in items] for i in items]\nres = C.b',
    'class C:\n    a = 1\n    b = [(lambda: a)() for i in items]\nres = C.b',
    'class C:\n    x = 1\n    y = [x for x in items]\n    z = x\nres = (C.y, C.z)',
    'class C:\n    n = 5\n    t = tuple(n for _ in range(n))\nres = C.t',
    'class C:\n    import os.path\n    sep = [os.sep for _ in items]\nres = 1',
    # Defaults are evaluated in the class body, a lambda's or a method's body is not.
    'class C:\n    x = 10\n    f = lambda self, y=x: (y, x)\nres = C().f()',
    'class C:\n    x = 10\n    f = lambda self, *, y=x: (y, x)\nres = C().f()',
    'class C:\n    x = 10\n    def f(self, y=x):\n        return (y, x)\nres = C().f()',
    'class C:\n    def f(self, a=a):\n        return a\n    g = lambda self, x=x: x\nres = (C().f(), C().g())',
    'class C:\n    a = 1\n    f = lambda self, a=a, b=[a for _ in items]: (a, b)\nres = C().f()',
    'class C:\n    x = 1\n    y = (lambda: x)()\nres = C.y',
    'class C:\n    x = 10\n    def f(self):\n        return [x + i for i in items]\nres = C().f()',
    # Classes in classes, and in methods.
    'class C:\n    x = 10\n    class D:\n        y = x\n        z = [x for _ in items]\nres = (C.D.y, C.D.z)',
    (
        'class C:\n    x = 10\n    def f(self):\n        class D:\n            x = 1\n            y = x + a\n'
        '            g = lambda self, z=x: (z, x)\n        return (D.y, D().g())\nres = C().f()'
    ),
    'def deco(c):\n    c.tag = a\n    return c\n@deco\nclass C:\n    a = 1\nres = (C.tag, C.a)',
    # A `match` capture is the class's name, and the scope's `a` is left alone.
    'class C:\n    match v:\n        case [a, b]:\n            y = a + b\nres = (C.y, a, getattr(C, "a", "MISSING"))',
    'class C:\n    match v:\n        case [a, b] if a < b:\n            y = [a for _ in items]\nres = (C.y, a, C.a)',
    # Nothing of ours is left on the class.
    (
        'class C:\n    match p:\n        case Point(x=q):\n            y = q\n'
        'res = (C.y, sorted(k for k in vars(C) if k.startswith("__rs")))'
    ),
    'class C:\n    def f(self):\n        match p:\n            case Point(x=q):\n                return q + a\nres = C().f()',
    # A class attribute named `globals` doesn't hide what the generated code reads.
    'class C:\n    globals = 1\n    t = template\n    def f(self):\n        return template\nres = (C.t is C().f(), C.globals)',
    'class C:\n    globals = 1\n    match p:\n        case Point(x=q):\n            y = q\nres = C.y',
    # ... with one `match` in another, and when its body is left early.
    (
        'class C:\n    match p:\n        case Point(x=q):\n            match p2:\n'
        '                case Point(x=r):\n                    y = q + r\nres = C.y'
    ),
    (
        'class C:\n    for item in [p]:\n        match item:\n            case Point(x=q):\n'
        '                y = q\n                break\nres = (C.y, [k for k in vars(C) if k.startswith("__rs")])'
    ),
    (
        'class C:\n    try:\n        match p:\n            case Point(x=q):\n                1 / 0\n'
        '    except ZeroDivisionError:\n        pass\nres = [k for k in vars(C) if k.startswith("__rs")]'
    ),
    # A class of the body itself in a pattern.
    'class C:\n    class Q:\n        pass\n    match Q():\n        case Q():\n            y = 1\nres = C.y',
    # A method's parameters are its own: not names of the class body or of the template after it.
    (
        'class C:\n    def f(self, a=a):\n        return a\n    def g(self, a=a):\n        return a\n'
        'res = (C().f(), C().g())'
    ),
    'class C:\n    def f(self, a):\n        return a\n    y = a\nres = (C().f(1), C.y)',
    'class C:\n    def f(self, a):\n        return a\nres = (C().f(1), a)',
    (
        'class C:\n    def f(self):\n        def inner(a):\n            return a\n        return inner(1)\n'
        'res = (C().f(), a)'
    ),
    # A walrus in what a function, a lambda or a class evaluates in the body binds the class's name.
    'class C:\n    f = lambda self, y=(k := 10): y\nres = (C().f(), C.k)',
    'class C:\n    def f(self, y=(k := 10)):\n        return y\nres = (C().f(), C.k)',
    'class C:\n    @(k := deco)\n    def f(self):\n        return 1\nres = (C().f(), C.k is deco)',
    'class C:\n    class D(k := object):\n        pass\nres = C.k is object',
    # A name the body binds is the template's while it isn't bound.
    'class C:\n    a = 1\n    del a\n    b = a\nres = C.b',
    'class C:\n    b = a\n    a = 1\nres = (C.b, C.a)',
    'class C:\n    if False:\n        a = 1\n    b = a\nres = C.b',
    'class C:\n    a: int\n    b = a\nres = C.b',
    'class C:\n    del zz\nres = 1',
    # `global`: the template's name.
    'class C:\n    global a\n    a = 42\nres = a',
    'class C:\n    global a\n    def a():\n        return 42\nres = (a(), hasattr(C, "a"))',
    'class C:\n    global a\n    class a:\n        v = 7\nres = (a.v, hasattr(C, "a"))',
    'class C:\n    global a\n    import math as a\nres = (a.pi, hasattr(C, "a"))',
    'class C:\n    global a\n    def a():\n        return 42\n    b = a()\n    del a\nres = C.b',
    'class C:\n    global a\n    a = 42\n    del a\nres = hasattr(C, "a")',
    # A `match` in a class inside a function that has a `match` of its own, taken or not.
    (
        'def f():\n    class C:\n        match p:\n            case Point(x=q):\n                y = q\n'
        '    match p2:\n        case Point(x=r):\n            z = r\n    return (C.y, z)\nres = f()'
    ),
    (
        'def f():\n    class C:\n        match p:\n            case Point(x=q):\n                y = q\n'
        '    if False:\n        match p2:\n            case Point(x=r):\n                z = r\n    return C.y\nres = f()'
    ),
    # A pattern's class or value the class body also binds: the class's once it is bound.
    'class C:\n    match p:\n        case Point(x=q):\n            Point = q\nres = C.Point',
    'class C:\n    match p:\n        case Point(x=q):\n            y = q\n    Point = int\nres = (C.y, C.Point)',
    'class C:\n    Point = int\n    del Point\n    match p:\n        case Point(x=q):\n            y = q\nres = C.y',
    (
        'class C:\n    Point = int\n    match p:\n        case Point(x=q):\n            y = q\n        case _:\n'
        '            y = "no"\nres = C.y'
    ),
    'class C:\n    match x:\n        case Kind.A:\n            y = 1\n    Kind = object\nres = C.y',
    # A name is bound after the header that defines it is evaluated, in a class body too.
    'class C:\n    class Point(Point):\n        pass\n    ok = Point.__mro__[1].__name__\nres = C.ok',
    'class C:\n    try:\n        1 / 0\n    except Fault as Fault:\n        y = type(Fault).__name__\nres = C.y',
    'class Point(Point):\n    pass\nres = Point.__mro__[1].__name__',
    '@deco\nclass deco(Point, metaclass=type(deco and Point)):\n    pass\nres = deco.__mro__[1].__name__',
    'try:\n    1 / 0\nexcept Fault as Fault:\n    y = type(Fault).__name__\nres = y',
    'try:\n    1 / 0\nexcept (Fault, ValueError) as Fault:\n    y = type(Fault).__name__\nres = y',
    (
        '@deco\nasync def deco(x=deco, *, y=deco) -> deco:\n    return x\n'
        'res = (deco.__defaults__[0] is deco, deco.__kwdefaults__["y"] is deco)'
    ),
    (
        'class C:\n    def m(self):\n        async def g(x=1):\n            return x\n        return g.__name__\n'
        'res = C().m()'
    ),
    # A parameter named like its `async def` method doesn't make that name the template's.
    'class C:\n    async def a(self, a=1):\n        return a\nres = a',
    (
        'class C:\n    async def a(self, *, a=1):\n        return a\n    y = a\n    def g(self):\n        return a\n'
        'res = (C.y is C.a, C().g())'
    ),
    # `global` in a method, or in a class inside one: the name outlives the method.
    (
        'class C:\n    def m(self):\n        class D:\n            global a\n            def a():\n                return 42\n'
        'C().m()\nres = a()'
    ),
    'class C:\n    def m(self):\n        global a\n        def a():\n            return 42\nC().m()\nres = a()',
    'class C:\n    def m(self):\n        global a\n        class a:\n            v = 7\nC().m()\nres = a.v',
    'class C:\n    def m(self):\n        global a\n        import math as a\nC().m()\nres = a.pi',
    'class C:\n    def m(self):\n        global a\n        a = 42\n        del a\nC().m()\nres = "ok"',
    # A `global` function's decorators and defaults are evaluated before its name is bound.
    'class C:\n    global a\n    def a(x=a):\n        return x\nres = a()',
    'class C:\n    global deco\n    @deco\n    def deco():\n        return 7\nres = deco()',
    # A class's name isn't bound while its body runs; its methods run later and read it.
    (
        'class Point:\n    b = Point\n    def m(self):\n        return Point\n'
        'res = (Point.b.__name__, Point().m() is Point)'
    ),
    'class Point:\n    class Point(Point):\n        pass\nres = Point.Point.__mro__[1].__name__',
    'class Point:\n    def m(self, x=Point):\n        return x\nres = Point().m().__name__',
    'class Point:\n    xs = [Point for _ in [1]]\nres = Point.xs[0].__name__',
    'class K:\n    v = 1\nclass K:\n    old = K.v\n    v = 2\nres = (K.old, K.v)',
    'class Zed:\n    b = Zed\nres = 1',
    'def f():\n    class Point:\n        b = Point\n    return Point.b\nres = f()',
    'class C:\n    class D:\n        def m(self):\n            return D\nres = C.D().m()',
    (
        'class Point:\n    def m(self):\n        class Inner:\n            b = Point\n        return Inner.b\n'
        'res = Point().m() is Point'
    ),
    # A type parameter's bound is evaluated once the class is bound.
    'class Q[T: Q]:\n    pass\nres = Q.__type_params__[0].__bound__ is Q',
    (
        'class Point:\n    def m[T: Point](self, x: T) -> T:\n        return x\n'
        'res = Point.m.__type_params__[0].__bound__ is Point'
    ),
    # A `global` binding that never runs changes nothing.
    'class C:\n    def m(self):\n        global a\n        def a():\n            return 42\n    y = a\nres = (C.y, a)',
    (
        'class C:\n    def m(self):\n        global a\n        def a():\n            return 42\n'
        '    def other(self):\n        return a\nres = C().other()'
    ),
    'class C:\n    if False:\n        global a\n        def a():\n            return 1\nres = a',
    (
        'class C:\n    def m(self):\n        global a\n        def a():\n            return 42\n'
        '    def other(self):\n        return a()\nC().m()\nres = (C().other(), a())'
    ),
    # `global` in a function whose enclosing method has a parameter of that name.
    (
        'class C:\n    def m(self, a):\n        def inner():\n            global a\n            return a\n'
        '        return (a, inner())\nres = C().m(10)'
    ),
    (
        'class C:\n    def m(self, a):\n        def inner():\n            global a\n            a = 55\n'
        '        inner()\n        return a\nres = (C().m(10), a)'
    ),
    (
        'class C:\n    def m(self, a):\n        def inner():\n            global a\n            def a():\n'
        '                return 7\n        inner()\n        return a\nres = (C().m(10), a())'
    ),
    (
        'class C:\n    def m(self, a):\n        def inner():\n            global a\n'
        '            return (lambda a: a)(3), (lambda: a)()\n        return inner()\nres = C().m(10)'
    ),
    # A `global` class named like the class around it, and other `global` bindings.
    (
        'class Point:\n    global Point\n    class Point:\n        b = Point\n    saved = Point.b\n'
        'res = Point.saved.__name__'
    ),
    (
        'def a():\n    return 1\nclass C:\n    def m(self):\n        global a\n        def a():\n            return 2\n'
        'r1 = a()\nC().m()\nres = (r1, a())'
    ),
    'class C:\n    global a\n    from math import pi as a, e as x\n    b = a\nres = (C.b, a, x)',
    (
        'class C:\n    def m(self):\n        global a, x\n        import os.path as a, math as x\n'
        'C().m()\nres = (a.sep, x.pi)'
    ),
    (
        'class C:\n    def m(self):\n        global a\n        class a:\n            v = 7\n            def me(self):\n'
        '                return a\nC().m()\nres = (a.v, a().me() is a)'
    ),
    # A builtin declared `global` and defined: the block's own, and the builtin again after `del`.
    (
        'class C:\n    global len\n    def len():\n        return 42\n    r1 = len()\n    del len\n'
        'res = (C.r1, len([1, 2, 3]))'
    ),
    'class C:\n    global len\n    def len():\n        return 42\nres = len()',
    'class C:\n    def m(self):\n        global len\n        def len():\n            return 42\nres = len([1])',
    # `global` in a class inside a function with a parameter of that name.
    'def f(a):\n    class C:\n        global a\n        b = a\n    return (a, C.b)\nres = f(10)',
    (
        'def f(a):\n    class C:\n        def m(self):\n            global a\n            return a\n'
        '    return (a, C().m())\nres = f(10)'
    ),
    # Type parameters are names of the class or function; a bound doesn't see the parameters.
    (
        'class C:\n    def m[T: Bound](self, Bound):\n        return Bound\n'
        'res = (C().m(5), C.m.__type_params__[0].__bound__.__name__)'
    ),
    'class Box[T](list[T]):\n    kind = T\nres = Box.kind is Box.__type_params__[0]',
    'class C:\n    def m[T](self):\n        return T\nres = C().m() is C.m.__type_params__[0]',
    (
        'class Box[a]:\n    kind = a\n    def get(self):\n        return a\n'
        'res = (Box.kind is Box.__type_params__[0], Box().get() is Box.__type_params__[0], a)'
    ),
    'class Box[T, U: T]:\n    pass\nres = Box.__type_params__[1].__bound__ is Box.__type_params__[0]',
    (
        'def f[T: Bound, *Ts, **P](x: T) -> T:\n    return x\n'
        'res = (f(3), f.__type_params__[0].__bound__.__name__, len(f.__type_params__))'
    ),
    # A bound in a class body reads the finished class's names.
    'class C:\n    class Inner[T: Inner]:\n        pass\nres = C.Inner.__type_params__[0].__bound__ is C.Inner',
    'class C:\n    Bound = "attr"\n    class Inner[T: Bound]:\n        pass\nres = C.Inner.__type_params__[0].__bound__',
    'class C:\n    Bound = str\n    def m[T: Bound](self):\n        return T.__bound__.__name__\nres = C().m()',
    # A default is evaluated outside the type parameters' scope.
    'def f[a](x=a):\n    return x\nres = f()',
    'class C:\n    def m[a](self, x=a, *, y=a):\n        return (x, y, a.__name__)\nres = C().m()',
    'class C[T]:\n    def m[U](self, x=a):\n        return (x, T.__name__, U.__name__)\nres = C().m()',
    # A type parameter named like its class or function.
    'class Box[Box]:\n    k = Box\nres = (Box.__name__, type(Box.k).__name__)',
    'class Box[Box]:\n    pass\nclass D(Box):\n    pass\nres = D.__mro__[1].__name__',
    'async def f[f]():\n    return 1\nres = f.__name__',
    'def f[f]():\n    return f\nres = (f.__name__, type(f()).__name__)',
    'class C:\n    def m(self):\n        async def f[f]():\n            return 1\n        return f.__name__\nres = C().m()',
    # A name the class body binds is not its class's type parameter of that name.
    'class Box[a]:\n    x = a\n    a = 1\nres = (Box.x, Box.a)',
    (
        'class Box[a]:\n    x = a\n    a = 1\n    def get(self):\n        return a\n'
        'res = (Box.x, type(Box().get()).__name__)'
    ),
    'class Box[a]:\n    a = 1\n    del a\n    x = a\nres = Box.x',
    # `type` statements.
    'type Alias[T] = list[T]\nres = (Alias.__name__, repr(Alias.__value__))',
    'type Alias = list[Bound]\nres = Alias.__value__',
    'type Alias[a] = list[a]\nres = (Alias.__name__, a)',
    'class C:\n    type Alias[T] = list[T]\n    v = repr(Alias.__value__)\nres = C.v',
    'class C:\n    Y = str\n    type Alias = list[Y]\n    v = Alias.__value__\nres = C.v',
    'class C:\n    def m(self):\n        type Alias = list[Bound]\n        return Alias.__value__\nres = C().m()',
    'class C:\n    global Alias\n    type Alias = int\nres = Alias.__value__',
    'type Alias = int\nclass C:\n    v = Alias\nres = C.v.__name__',
    # A `type` statement's value and bounds read the alias itself: its name is bound first.
    'type Tree = list[Tree]\nres = Tree.__value__ == list[Tree]',
    'type Tree[T] = T | list[Tree[T]]\nres = repr(Tree.__value__)',
    'type A[T: A] = list[T]\nres = A.__type_params__[0].__bound__ is A',
    'type A[T = A] = list[T]\nres = A.__type_params__[0].__default__ is A',
    'type Point = Point\nres = Point.__value__ is Point',
    'def f():\n    type Tree = list[Tree]\n    return Tree.__value__ == list[Tree]\nres = f()',
    'class C:\n    def m(self):\n        type Tree = list[Tree]\n        return Tree.__value__ == list[Tree]\nres = C().m()',
    (
        'class C:\n    def m(self):\n        global Tree\n        type Tree = list[Tree]\n'
        'C().m()\nres = Tree.__value__ == list[Tree]'
    ),
    'type T[T] = list[T]\nres = (T.__name__, repr(T.__value__))',
    # A name the class body binds is, before that, the template's: never a type parameter, a
    # parameter or a local of what is around the class.
    'class Outer[a]:\n    class Inner:\n        x = a\n        a = 1\nres = (Outer.Inner.x, Outer.Inner.a)',
    'class Outer[a]:\n    class Inner[a]:\n        x = a\n        a = 1\nres = (Outer.Inner.x, Outer.Inner.a)',
    (
        'class Outer[a]:\n    def m(self):\n        class Inner:\n            x = a\n            a = 1\n'
        '        return (Inner.x, Inner.a)\nres = Outer().m()'
    ),
    'def f[a]():\n    class Inner:\n        x = a\n        a = 1\n    return (Inner.x, Inner.a)\nres = f()',
    (
        'class Outer:\n    def m(self, a):\n        class Inner:\n            x = a\n            a = 1\n'
        '        return (Inner.x, Inner.a)\nres = Outer().m(42)'
    ),
    'def f(a):\n    class C:\n        x = a\n        a = 1\n    return (C.x, C.a)\nres = f(42)',
    (
        'def f():\n    def a():\n        pass\n    class C:\n        x = a\n        a = 1\n'
        '    return (C.x, C.a)\nres = f()'
    ),
    (
        'class O:\n    def m(self):\n        try:\n            1 / 0\n        except Fault as a:\n'
        '            class C:\n                x = a\n                a = 1\n            return (C.x, C.a)\n'
        'res = O().m()'
    ),
    (
        'class O:\n    def m(self, Kind):\n        class C:\n            match 5:\n                case Kind():\n'
        '                    r = 1\n                case _:\n                    r = 2\n            Kind = 1\n'
        '        return C.r\nres = O().m(int)'
    ),
    'def a():\n    return 3\nclass Box[a]:\n    x = a\n    a = 1\nres = (Box.x(), Box.a)',
    # `global` of a name that is a type parameter of the class around it.
    (
        'class Box[a]:\n    def m(self):\n        global a\n        old = a\n        a = 200\n        return old\n'
        'res = (Box().m(), a)'
    ),
    'class Box[a]:\n    global a\n    x = a\n    a = 200\nres = (Box.x, a)',
    'class Box[a]:\n    global a\n    del a\nres = a',
    'class Box[a]:\n    def m(self):\n        global a\n        del a\nBox().m()\nres = a',
    'class Box[a]:\n    def m(self):\n        global a\n        def a():\n            return 7\nBox().m()\nres = a()',
    'class Box[a]:\n    def m(self):\n        global a\n        type a = int\nBox().m()\nres = a.__value__',
    'class Box[Box]:\n    def m(self):\n        global Box\n        return Box.__name__\nres = Box().m()',
    (
        'class C:\n    try:\n        1 / 0\n    except Fault as a:\n        pass\n'
        '    def m(self):\n        global a\n        return a\nres = C().m()'
    ),
    # `global` of the class being defined, in one of its methods: the class, bound by then.
    'class Base:\n    def m(self):\n        global Base\n        return Base.__name__\nres = Base().m()',
    'class Point:\n    def m(self):\n        global Point\n        return Point.__name__\nres = Point().m()',
    'class Base:\n    def m(self):\n        global Base\n        Base = 99\nBase().m()\nres = Base',
    (
        'class Base:\n    class Inner:\n        def m(self):\n            global Base\n            Base = 99\n'
        'Base.Inner().m()\nres = Base'
    ),
    'class Base:\n    class Inner:\n        global Base\n        type X = Base\nres = Base.Inner.X.__value__ is Base',
    (
        'class Base:\n    def m(self):\n        class Inner:\n            x = Base\n            Base = 1\n'
        '        return Inner.x\nres = Base().m().__name__'
    ),
    # A comprehension's targets in a class body are its own names, not stores in the scope.
    'class C:\n    values = [a for a in items]\nres = (a, C.values)',
    'class C:\n    values = {a: x for a, x in enumerate(items)}\nres = (a, x, C.values)',
    'class C:\n    values = [a + i for a in items for i in items if a]\nres = (a, C.values)',
    'class C:\n    a = 5\n    values = list(a for a in items)\nres = (C.a, C.values, a)',
    # A class attribute or a parameter named `econtext` doesn't hide the scope from lookups.
    'class C:\n    econtext = "test"\n    value = a\nres = (C.value, C.econtext)',
    'class C:\n    def m(self, econtext):\n        return (a, econtext)\nres = C().m(1)',
    # A name in the class's namespace that no statement of the body binds.
    'class C:\n    locals()["label"] = "Ready"\n    value = label\nres = C.value',
    'class C:\n    locals()["a"] = "Ready"\n    value = a\nres = (C.value, a)',
    (
        'class C:\n    locals()["Kind"] = int\n    match 5:\n        case Kind():\n            r = 1\n'
        '        case _:\n            r = 2\nres = C.r'
    ),
    # `nonlocal` names a local of the function that binds it.
    (
        'class C:\n    def method(self):\n        n = 0\n        def inc():\n            nonlocal n\n'
        '            n += 1\n        inc()\n        return n\nres = C().method()'
    ),
    (
        'class C:\n    def method(self, n):\n        def inc():\n            nonlocal n\n            n += a\n'
        '        inc()\n        return n\nres = (C().method(1), a)'
    ),
    (
        'def counter():\n    n = 0\n    def inc():\n        nonlocal n\n        n += 1\n        return n\n'
        '    return inc\ninc = counter()\nres = (inc(), inc())'
    ),
    (
        'def f():\n    x = 1\n    class C:\n        nonlocal x\n        x = 2\n        y = x\n'
        '    return (x, C.y)\nres = f()'
    ),
    # An exception target declared `global` is the template's name, unbound after the handler.
    'class C:\n    global a\n    try:\n        1 / 0\n    except Fault as a:\n        pass\nres = a',
    'class C:\n    global a\n    try:\n        1 / 0\n    except Fault as a:\n        k = type(a).__name__\nres = C.k',
    (
        'class C:\n    def m(self):\n        global a\n        try:\n            1 / 0\n'
        '        except Fault as a:\n            return type(a).__name__\nres = (C().m(), "a" in globals())'
    ),
    'class C:\n    global a\n    try:\n        pass\n    except Fault as a:\n        pass\nres = a',
    # A pattern that matches binds its captures even when its guard is false.
    (
        'class C:\n    def method(self):\n        match 42:\n            case int() as a if False:\n'
        '                pass\n        return a\nres = C().method()'
    ),
    'match [1, 2]:\n    case [a, x] if a > x:\n        r = 1\n    case [a, x] if a < x:\n        r = 2\nres = (a, x, r)',
    # A capture the guard itself rebinds keeps the guard's value, matched or not.
    'class C:\n    def m(self):\n        match 1:\n            case a if (a := 2): pass\n        return a\nres = C().m()',
    'class C:\n    def m(self):\n        match 1:\n            case a if (a := 2) and False: pass\n            case _: pass\n        return a\nres = C().m()',
    'match (1, 2):\n    case (a, x) if (x := a + 10): pass\nres = (a, x)',
    'match 1:\n    case a if (lambda: 5)(): pass\nres = a',
    # A capture, or a walrus in a comprehension, is a local of its function for a `nonlocal`.
    (
        'class C:\n    def m(self):\n        match (1, [2]):\n            case (n, [*rest]): pass\n'
        '        def bump():\n            nonlocal n, rest\n            n += 1\n            rest = rest + [n]\n'
        '        bump()\n        return n, rest\nres = C().m()'
    ),
    (
        'class C:\n    def m(self):\n        [(n := i) for i in [5]]\n        def get():\n'
        '            nonlocal n\n            return n\n        return get()\nres = C().m()'
    ),
    # A value or class pattern whose first name is one the lookup object might have had.
    'class C:\n    match 42:\n        case names.x: v = 1\nres = C.v',
    'match 42:\n    case names.x: v = 1\nres = v',
    # A comprehension's attribute or subscript target reads its object from the scope.
    'class C:\n    w = [p.x for p.x in [5, 5]]\nres = (C.w, p.x)',
    'class C:\n    w = [v[0] for v[0] in [3, 3]]\nres = (C.w, v)',
    # A comprehension inside a class body's comprehension has its own targets too.
    'class C:\n    w = [[a for a in row] for row in [(1, 2)]]\nres = (C.w, a)',
    'class C:\n    w = {k: [a for a in r] for k, r in {1: (1, 2)}.items()}\nres = (C.w, a)',
    'class C:\n    w = list(list(a for a in r) for r in [(1, 2)])\nres = (C.w, a)',
    'class C:\n    x = 5\n    w = [[x for _ in r] for r in [(1,)]]\nres = C.w',
    # An `econtext` put in the class's namespace doesn't hide the scope.
    'class C:\n    locals()["econtext"] = 42\n    w = a\n    a = 5\n    y = a\nres = (C.w, C.y)',
    'class C:\n    locals()["econtext"] = 42\n    global g\n    g = 3\n    w = [a for _ in (1,)]\nres = (g, C.w)',
    # Nor does one the block binds anywhere: a local, a loop target, a parameter around a lambda.
    'class C:\n    def m(self, econtext):\n        return (lambda: a)()\nres = C().m(1)',
    'class C:\n    def m(self):\n        econtext = "test"\n        return (a, econtext)\nres = C().m()',
    'def m():\n    r = 0\n    for econtext in items:\n        r = a + econtext\n    return r\nres = m()',
    'def f():\n    econtext = "test"\n    class C:\n        w = a\n    return C.w\nres = f()',
    'econtext = "test"\nres = a',
    # A name a function only deletes is its local for a `nonlocal`.
    (
        'class C:\n    def m(self):\n        if False:\n            del a\n        def init():\n'
        '            nonlocal a\n            a = 42\n        init()\n        return a\nres = C().m()'
    ),
    # A generator expression that runs after the class statement reads the class.
    'class Base:\n    gen = (Base for _ in [1])\nres = list(Base.gen)[0] is Base',
    'class Point:\n    gen = (Point for _ in [1])\nres = list(Point.gen)[0] is Point',
    'class Point:\n    now = tuple(Point for _ in [1])\nres = Point.now[0] is Point',
    # An `except ... as` name is the class body's own.
    'class Box[a]:\n    b = a\n    try:\n        pass\n    except Fault as a:\n        pass\nres = Box.b',
    (
        'def f(a):\n    class C:\n        try:\n            1 / 0\n        except Fault as a:\n            pass\n'
        '        b = a\n    return C.b\nres = f(1)'
    ),
    # A handler unbinds a parameter or a `nonlocal` local of the function it is in.
    (
        'class C:\n    def m(self, a):\n        try:\n            1 / 0\n        except Fault as a:\n            pass\n'
        '        return a\nres = C().m(42)'
    ),
    (
        'def f():\n    a = 1\n    def g():\n        nonlocal a\n        try:\n            1 / 0\n'
        '        except Fault as a:\n            pass\n        return a\n    return g()\nres = f()'
    ),
]


@pytest.mark.parametrize('block', CLASS_BODIES)
def test_class_bodies_in_code_blocks_scope_names_as_python_does(block: str) -> None:
    # Chameleon has no class scoping to compare with (a class body's assignments are stored in the
    # template scope), so the block is run as plain Python, the render data its globals.
    def plain() -> Any:
        namespace = {**CLASS_DATA, 'template': None}
        exec(block, namespace)  # noqa: S102
        return namespace['res']

    def rendered() -> Any:
        seen: list[Any] = []
        chameleon_rs.PageTemplate(f'<?python\n{block}\n?>${{seen.append(res)}}')(**CLASS_DATA, seen=seen)
        return seen[0]

    try:
        expected = plain()
    except Exception as error:  # noqa: BLE001
        with pytest.raises(type(error)):
            rendered()
        return
    assert rendered() == expected


def test_a_failed_visit_leaves_no_lambda_scope_behind() -> None:
    class Failing(Rewriter):
        def visit_Constant(self, node: ast.Constant) -> ast.AST:
            raise RuntimeError

    rewriter = Failing({}, code_block=True)
    with pytest.raises(RuntimeError):
        rewriter.visit(ast.parse('lambda x=1: x', mode='eval'))
    assert len(rewriter.scopes) == 1


def test_nonlocal_in_a_code_block() -> None:
    # `SyntaxError: no binding for nonlocal 'n' found` in Chameleon, which stores `n = 0` in
    # the scope: here the name is the enclosing function's local, and the scope's `n` is left.
    source = (
        '<?python\ndef counter():\n    n = 0\n    def inc():\n        nonlocal n\n        n += 1\n'
        '        return n\n    return inc\ninc = counter()\n?>${inc()} ${inc()} ${n}'
    )
    assert chameleon_rs.PageTemplate(source)(n='data') == '1 2 data'
    with pytest.raises(SyntaxError):
        chameleon.PageTemplate(source)


# -- What expressions, slot fills and partials see -------------------------------------------


@pytest.mark.parametrize(
    'expression',
    ['eval("helper()")', '"helper" in locals()', '"helper" in dir()', '"helper" in vars()', '"helper" in globals()'],
)
@pytest.mark.parametrize('wrap', ['${%s}', '${(lambda: %s)()}'])
def test_frame_builtins_see_what_a_code_block_defined(expression: str, wrap: str) -> None:
    # A code block's `def` is a local of Chameleon's render function, which `eval`, `locals`, `dir`
    # and `vars` called there see.
    source = '<?python\ndef helper(): return 7\n?>' + wrap % expression

    def outcome(engine: Any) -> str:
        try:
            return engine.PageTemplate(source)()  # type: ignore[no-any-return]
        except NameError as e:
            return f'NameError: {str(e).splitlines()[0]}'

    assert outcome(chameleon_rs) == outcome(chameleon)


CODE_BLOCK = '<?python\nimport os\ndef fmt(x):\n    return f"[{x}]"\n?>'


LAYOUT = (
    '<div metal:define-macro="wrap"><span metal:define-slot="body"/>|<span metal:define-slot="foot">f</span></div>'
    '<div metal:define-macro="outer"><div metal:use-macro="macros.wrap">'
    '<b metal:fill-slot="body"><i metal:define-slot="inner"/></b></div></div>'
)


@pytest.mark.parametrize(
    'body',
    [
        (
            '<div metal:use-macro="layout.macros.wrap"><b metal:fill-slot="body">${fmt(42)}</b>'
            '<u metal:fill-slot="foot">${os.sep}</u></div>'
        ),
        # A fill passed on through a second macro, in a loop, and a fill inside a fill.
        '<div metal:use-macro="layout.macros.outer"><b metal:fill-slot="inner">${fmt(7)}</b></div>',
        (
            '<i tal:repeat="i (1, 2)"><div metal:use-macro="layout.macros.wrap">'
            '<b metal:fill-slot="body">${fmt(i)}</b></div></i>'
        ),
        (
            '<div metal:use-macro="layout.macros.wrap"><b metal:fill-slot="body"><div metal:use-macro="layout.macros.wrap">'
            '<b metal:fill-slot="body">${fmt(1)}</b></div>${fmt(2)}</b></div>${fmt(3)}'
        ),
        # A code block in the fill itself, and one in a macro of the template.
        (
            '<div metal:use-macro="layout.macros.wrap"><b metal:fill-slot="body">'
            '<?python\ndef g(): return fmt(5)\n?>${g()}</b></div>${fmt(0)}'
        ),
        (
            '<div metal:define-macro="m"><?python\ndef h(): return 9\n?><div metal:use-macro="layout.macros.wrap">'
            '<b metal:fill-slot="body">${h()}</b></div></div><x metal:use-macro="template.macros.m"/>${fmt(1)}'
        ),
    ],
)
@pytest.mark.parametrize('layout_engine', [chameleon, chameleon_rs])
def test_a_slot_fill_sees_what_a_code_block_defined(body: str, layout_engine: Any) -> None:
    # Chameleon's fill is a closure of the function that defines it, so it reads the `def`s and
    # imports of a code block there: the usual page has helpers at the top and content in a layout's
    # slot.
    def render(engine: Any) -> str:
        layout = layout_engine.PageTemplate(LAYOUT)
        return engine.PageTemplate(CODE_BLOCK + body)(layout=layout)  # type: ignore[no-any-return]

    assert render(chameleon_rs) == render(chameleon)


LOOP_MACRO = '<div metal:define-macro="loop"><i tal:repeat="i range(2)"><b metal:define-slot="body"/></i></div>'


FILL_USE = '<div metal:use-macro="template.macros.loop"><b metal:fill-slot="body">%s</b></div>'


BOUND_NAMES = [
    # What a fill's code block binds is the fill's own: afterwards the page's again, or the data.
    (FILL_USE % '<?python def x(): return "fill" ?>${x()}' + '${x}', {'x': 'data'}, ['fill', 'data']),
    (FILL_USE % '<?python class x: pass ?>${x.__name__}' + '${x}', {}, 'NameError'),
    (FILL_USE % '<?python import os as x ?>${x.sep}' + '${x}', {'x': 'data'}, ['/', 'data']),
    (
        '<?python def x(): return "page" ?>' + FILL_USE % '<?python def x(): return "fill" ?>${x()}' + '${x()}',
        {},
        ['fill', 'page'],
    ),
    # Fresh on each run of the fill, and what it calls from the page still reads the page's.
    (
        '<?python\ndef x(): return "page"\ndef use(): return x()\n?>'
        + FILL_USE % '${use()}<?python def x(): return "fill" ?>${x()}${use()}',
        {},
        ['pagefillpage'],
    ),
    # A fill inside a fill, and the page after both.
    (
        FILL_USE
        % ('<?python def x(): return "1" ?>' + FILL_USE % '<?python def y(): return "2" ?>${x()}${y()}' + '${y}')
        + '${x}${y}',
        {'x': 'X', 'y': 'Y'},
        ['12', 'Y', 'XY'],
    ),
    # A builtin a fill rebinds.
    (FILL_USE % '<?python len = 5 ?>${len}' + '${len("abc")}', {}, ['5', '3']),
    # A name the fill binds is its local throughout, unset until then: not the page's.
    (
        '<?python def x(): return "page" ?>'
        + FILL_USE % '${x() | "unset"}<?python def x(): return "fill" ?>${x()}'
        + '${x()}',
        {},
        ['unsetfill', 'page'],
    ),
    ('<?python def x(): return 1 ?>' + FILL_USE % '<?python for x in (): pass ?>${x}', {}, 'UnboundLocalError'),
    ('<?python def x(): return 1 ?>' + FILL_USE % '<?python del x ?>', {}, 'UnboundLocalError'),
    ('<?python import os as n ?>' + FILL_USE % '<?python n = str(n) ?>', {}, 'UnboundLocalError'),
    (
        '<?python def e(): return 1 ?>' + FILL_USE % '<?python\ntry: 1\nexcept ValueError as e: pass\n?>${e}',
        {'e': 'data'},
        ['data'],
    ),
    # One the page may not have bound.
    ('<?python\nif 0:\n    def x(): return 1\n?>' + FILL_USE % '${x()}', {}, 'NameError'),
    # A page's function reads the page's scope, whatever the fill that calls it defines.
    (
        '<?python def f(): return q ?>' + FILL_USE % '<u tal:define="q 5">${f()}<?python z = 1 ?>${f()}</u>' + '${f()}',
        {'q': 1},
        ['11', '1'],
    ),
    # A function's parameters and what its body binds end with it.
    ('<?python def f(a, *b, c=1, **d): return a ?>${f(1)}${a}${b}${c}${d}', dict.fromkeys('abcd', 'D'), ['1DDDD']),
    ('<?python def f(a): return a ?>${a}', {}, 'NameError'),
    (
        '<?python\ndef f():\n    import os as x\n    def y(): return x.sep\n    return y()\n?>${f()}${x}${y}',
        {'x': 'X', 'y': 'Y'},
        ['/XY'],
    ),
    ('<?python def f(f): return f ?>${f(1)}', {}, ['1']),
    # A `match` capture is the template's, one named like a builtin too, and only of a case
    # whose guard is true.
    ('<?python\nmatch {"id": 7}:\n    case {"id": id}: y = id + 1\n?>${id} ${y}', {'id': 'data'}, ['7', '8']),
    (
        '<?python\ndef f(v):\n    match v:\n        case {"id": id}: return id\nr = f({"id": "T"})\n?>${id} ${r}',
        {},
        ['T'],
    ),
    ('<?python\nmatch 3:\n    case x if x > 5: pass\n?>${x}', {'x': 'data'}, ['data']),
    ('<?python\nmatch 3:\n    case x if x > 5: pass\n?>${x}', {}, 'NameError'),
    ('<?python\nmatch 1:\n    case x if (x := 2): pass\n?>${x}', {}, ['2']),
    # `except ... as` over a parameter: afterwards the data's, if there is one.
    (
        '<?python\ndef f(e):\n    try: 1 / 0\n    except Exception as e: pass\n    return e\n?>${f(5)}',
        {'e': 'data'},
        ['data'],
    ),
    (
        '<?python\ndef f(e):\n    try: 1 / 0\n    except Exception as e: pass\n    return e\n?>${f(5)}',
        {},
        'UnboundLocalError',
    ),
    # Not what it declares `global`: a builtin's name, bound for the rest of the template.
    ('<?python\ndef f():\n    global len\n    len = 3\nf()\n?>${len}', {}, ['3']),
    ('<?python\ndef f():\n    global len\n    def len(x): return "G"\nf()\n?>${len("ab")}', {}, ['G']),
    ('<?python\ndef f():\n    global id\n    import os as id\nf()\n?>${id.sep}', {}, ['/']),
    ('<?python\ndef f():\n    len = 3\n    return len\n?>${f()}${len("ab")}', {}, ['32']),
]


@pytest.mark.parametrize('foreign', [False, True], ids=['own-macro', 'stock-macro'])
@pytest.mark.parametrize(('source', 'data', 'want'), BOUND_NAMES)
def test_names_end_with_their_function_or_fill(source: str, data: dict[str, Any], want: Any, foreign: bool) -> None:
    # The macro may be a stock Chameleon template's, which runs the fill through another path.
    if foreign:
        source = source.replace('template.macros', 'layout.macros')
        data = {**data, 'layout': chameleon.PageTemplate(LOOP_MACRO)}
    else:
        source = LOOP_MACRO + source

    def outcome(engine: Any) -> str:
        try:
            return engine.PageTemplate(source)(**data)
        except NameError as e:
            return type(e).__name__

    got = outcome(chameleon_rs)
    assert got == outcome(chameleon)
    if isinstance(want, str):
        assert got == want
    else:
        text = re.sub(r'<[^>]*>', ' ', got)
        assert list(dict.fromkeys(text.split())) == want


@pytest.mark.parametrize(
    ('source', 'expected'),
    [
        ('${render_partial("item.pt", v=fmt(21))}', '<li>[21]</li>'),
        ('${render_partial("it" + os.path.basename("em.pt"), v=os.sep)}', f'<li>{os.sep}</li>'),
        ('<i tal:repeat="i (1, 2)">${render_partial("item.pt", v=fmt(i) + fmt(a))}</i>', None),
    ],
)
def test_a_partials_arguments_see_what_a_code_block_defined(
    source: str, expected: Optional[str], configured: Path
) -> None:
    # `fmt` is a code block's name, not one in the scope: the native partial call has to see it.
    (configured / 'item.pt').write_text('<li>${v}</li>')
    out = chameleon_rs.PageTemplate(CODE_BLOCK + source)(a=3)
    assert out == (expected or '<i><li>[1][3]</li></i>\n<i><li>[2][3]</li></i>')
