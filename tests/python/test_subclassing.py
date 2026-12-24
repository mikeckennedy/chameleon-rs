"""Chameleon's expression type classes subclassed the way z3c.pt (Zope, Plone) does it: the classes
compile natively when a template names them, and a subclass compiles as Chameleon's would, through
the AST bridge."""

from __future__ import annotations

import ast
import functools
import gc
import weakref
from typing import Any, ClassVar

import chameleon
import chameleon.astutil
import chameleon.codegen
import chameleon.compiler
import chameleon.tales
import chameleon.utils
import chameleon_rs
import chameleon_rs.astutil
import chameleon_rs.codegen
import chameleon_rs.compiler
import chameleon_rs.tales
import chameleon_rs.utils
import pytest
from exprtest import render

ENGINES = [chameleon, chameleon_rs]


def subclassing_template(engine: Any) -> Any:
    """A template class with types built as z3c.pt builds its own."""
    tales = engine.tales
    astutil = engine.astutil

    class PythonExpr(tales.PythonExpr):
        # z3c.pt: compiles with `translate`, and `path()` reaches a template builtin.
        builtins: ClassVar[dict[str, Any]] = {
            'path': engine.codegen.template(
                'tales(econtext, rcontext, name)',
                tales=astutil.Builtin('tales'),
                name=ast.Constant('python'),
                mode='eval',
            )
        }

        def __call__(self, target: Any, engine_: Any) -> Any:
            return self.translate(self.expression, target)

        def rewrite(self, node: ast.Name) -> Any:
            builtin = self.builtins.get(node.id)
            if builtin is not None:
                return engine.codegen.template(
                    'get(name) if get(name) is not None else builtin',
                    get=astutil.Builtin('get'),
                    name=ast.Constant(node.id),
                    builtin=builtin,
                    mode='eval',
                )
            return None

        @property
        def transform(self) -> Any:
            return astutil.NameLookupRewriteVisitor(self.rewrite)

    class ExistsExpr(tales.ExistsExpr):
        # z3c.pt: normalizes its text and leaves compiling to the base class.
        def __init__(self, expression: str) -> None:
            super().__init__('nocall:' + expression)

    class NocallExpr(tales.PythonExpr):
        pass

    class NotExpr(tales.NotExpr):
        pass

    class StructureExpr(tales.StructureExpr):
        pass

    class ImportExpr(tales.ImportExpr):
        pass

    class Template(engine.PageTemplate):
        expression_types: ClassVar[dict[str, Any]] = {
            **engine.PageTemplate.expression_types,
            'python': PythonExpr,
            'exists': ExistsExpr,
            'nocall': NocallExpr,
            'not': NotExpr,
            'structure': StructureExpr,
            'import': ImportExpr,
        }

        @property
        def builtins(self) -> dict[str, Any]:
            builtins = {**super().builtins}
            builtins['tales'] = engine.compiler.ExpressionEvaluator(self.engine, builtins)
            return builtins

    return Template


CASES = [
    ('<p>${x.upper()}</p>', {'x': 'a'}),
    ('<p tal:content="x.title">t</p>', {'x': {'title': 'from a key'}}),
    ('<p tal:content="missing | x">t</p>', {'x': 'fallback'}),
    ('<p tal:content="python: path(\'x + 1\')">t</p>', {'x': 1}),
    ('<p tal:content="exists: x">t</p>', {'x': 1}),
    ('<p tal:content="exists: missing">t</p>', {}),
    ('<p tal:content="not: x">t</p>', {'x': 0}),
    ('<p tal:content="structure: x">t</p>', {'x': '<b>b</b>'}),
    ("<p tal:content=\"import: os.path.join('a', 'b')\">t</p>", {}),
    ('<p tal:content="python: 1 +">t</p>', {}),
    ('<p class="a-${x} b-${y}">t</p>', {'x': 1, 'y': 2}),
]


@pytest.mark.parametrize(('source', 'scope'), CASES)
def test_subclassed_types_compile_as_chameleons(source: str, scope: dict[str, Any]) -> None:
    want = render(chameleon, source, scope, subclassing_template(chameleon))
    got = render(chameleon_rs, source, scope, subclassing_template(chameleon_rs))
    assert got == want


def test_named_types_still_compile_natively() -> None:
    for cls in (
        chameleon_rs.tales.PythonExpr,
        chameleon_rs.tales.ExistsExpr,
        chameleon_rs.tales.NotExpr,
        chameleon_rs.tales.StructureExpr,
        chameleon_rs.tales.ImportExpr,
    ):
        assert chameleon_rs.tales.native_spec(cls)[0] != 'custom'
        assert chameleon_rs.tales.native_spec(type('Sub', (cls,), {}))[0] == 'custom'


@pytest.mark.parametrize('engine', ENGINES)
def test_template_engine_and_expression_parser(engine: Any) -> None:
    template = engine.PageTemplate('<p/>')
    parser = template.expression_parser
    assert parser.factories is template.expression_types
    assert parser.default == 'python'
    assert template.engine().__class__ is engine.compiler.ExpressionEngine


@pytest.mark.parametrize('engine', ENGINES)
def test_evaluator_without_a_python_type(engine: Any) -> None:
    """z3c.pt's evaluator knows only `path`; the result still comes out."""
    parser = engine.tales.ExpressionParser({'upper': chameleon_rs_upper(engine)}, 'upper')
    evaluator = engine.compiler.ExpressionEvaluator(
        functools.partial(engine.compiler.ExpressionEngine, parser), {'unused': 1}
    )
    assert evaluator(engine.utils.Scope({'x': 'abc'}), {}, 'upper', 'x') == 'ABC'


def chameleon_rs_upper(engine: Any) -> Any:
    class UpperExpr(engine.tales.TalesExpr):
        def translate(self, expression: str, target: Any) -> Any:
            return engine.codegen.template(
                'target = str(name).upper()', target=target, name=ast.Name(id=expression.strip(), ctx=ast.Load())
            )

    return UpperExpr


@pytest.mark.parametrize('engine', ENGINES)
def test_chameleons_doctest_helper(engine: Any) -> None:
    tales = engine.tales
    assert tales.test(tales.PythonExpr('foo | 2 + 2 | 5')) == 4
    assert tales.test(tales.ExistsExpr('int(None)'), tales.SimpleEngine(tales.PythonExpr)) == 0


def upper_function() -> Any:
    return str.upper


def shared_node_type(engine: Any) -> Any:
    """A type that hands every expression the same nodes, as Zope's untrusted ``python:``
    shares one ``Static`` per builtin."""
    shared = engine.astutil.Static(ast.Call(func=engine.astutil.Symbol(upper_function), args=[], keywords=[]))

    class Up:
        def __init__(self, expression: str) -> None:
            self.expression = expression

        def __call__(self, target: Any, engine_: Any) -> Any:
            call = ast.Call(func=shared, args=[ast.Constant(self.expression.strip())], keywords=[])
            return [ast.Assign(targets=[target], value=call)]

    return Up


@pytest.mark.parametrize('engine', ENGINES)
def test_a_types_shared_nodes_survive_compiling(engine: Any) -> None:
    types = {**engine.PageTemplate.expression_types, 'up': shared_node_type(engine)}
    for i in range(3):
        assert engine.PageTemplate(f'<p>${{up: a{i}}}</p>${{up: b}}', expression_types=types)() == f'<p>A{i}</p>B'


@pytest.mark.parametrize('engine', ENGINES)
def test_error_report_uses_the_templates_value_repr_without_a_template_builtin(engine: Any) -> None:
    """Zope's templates set ``value_repr = repr``, and z3c.pt's builtins have no `template`."""

    class Template(engine.PageTemplate):
        value_repr = staticmethod(repr)

        @property
        def builtins(self) -> dict[str, Any]:
            return {'nothing': None}

    with pytest.raises(ZeroDivisionError) as info:
        Template('<p>${1/0}</p>')(obj={'a': 1})
    assert "obj: {'a': 1}" in str(info.value)


def joined(*parts: Any) -> str:
    return '+'.join(map(str, parts))


def block_template(engine: Any) -> Any:
    """A template class whose types all run through the bridge, `python` included."""
    tales, template = engine.tales, engine.codegen.template

    class Python(tales.PythonExpr):
        pass

    class Upper(tales.PythonExpr):
        def translate(self, expression: str, target: Any) -> Any:
            return super().translate(expression, target) + template('target = str(target).upper()', target=target)

    class Raw:
        """Python without `PythonExpr`'s attribute lookups: only the names are the compiler's."""

        def __init__(self, expression: str) -> None:
            self.expression = expression.strip()

        def __call__(self, target: Any, engine_: Any) -> Any:
            return [ast.Assign(targets=[target], value=ast.parse(self.expression, mode='eval').body)]

    class Both(Raw):
        """Its own code reads a block's `f`, before and after a sub-expression that does too."""

        def __call__(self, target: Any, engine_: Any) -> Any:
            symbol = engine.astutil.Symbol
            first = template('target = join("first", f(1))', target=target, join=symbol(joined))
            # Its own for each expression: Chameleon has them all in one function.
            name = f'__inner_{len(self.expression)}'
            names = {'inner': ast.Name(name, ast.Load()), 'join': symbol(joined)}
            last = template('target = join(target, inner), f(2)', target=target, **names)
            return first + engine_.parse(self.expression).assign_value(ast.Name(name, ast.Store())) + last

    class Template(engine.PageTemplate):
        expression_types: ClassVar[dict[str, Any]] = {
            **engine.PageTemplate.expression_types,
            'python': Python,
            'upper': Upper,
            'raw': Raw,
            'both': Both,
        }

    return Template


F = '<?python def f(x=5): return x ?>'
UNSET = '<x tal:condition="False"><?python def g(): return 1 ?></x>'
SLOTS = '<x tal:condition="False"><b metal:define-macro="m"><i metal:define-slot="s"/></b></x>'
FILL = '<b metal:use-macro="template.macros[\'m\']"><i metal:fill-slot="s">{}</i></b>'

BLOCK_CASES = [
    # What a block can define.
    F + '${f()}',
    '<?python import math ?>${math.floor(2.5)}',
    '<?python from math import floor as down ?>${down(3.5)}',
    '<?python y = 5 ?>${y}',
    '<?python class A: pass ?>${A.__name__}${type(A()).__name__}',
    '<?python len = lambda x: 42 ?>${len([])}',
    # Beside the scope, the builtins and the aliases.
    F + '${f(d.k)}${d.k}${f(d["k"])}${econtext["x"]}',
    F + '${f(template).__class__.__name__}${f(translate) is translate}${f(__default)}',
    F + '<a k="v">${f(attrs)["k"]}</a><a tal:content="f(default)">kept</a>',
    F + '${[f(i) for i in range(3)]}${f(f(f(2)))}${max(f(1), f(2))}',
    F + '<x tal:define="f 3">${f(4)}</x>',
    # As the render function's locals.
    F + "${'f' in locals()}${'f' in vars()}${'f' in dir()}${eval('f(2)')}",
    # A lambda doesn't see them.
    F + '${(lambda a: f(a))(4)}',
    # Before the block has run, and when it never does.
    '${f() | "none"}' + F + '${f()}',
    '${f()}' + F,
    UNSET + '${g()}',
    UNSET + '${g() | "unset"}',
    # Pipes and the other types.
    F + '${missing | f(7)}${f(1 // 0) | f(8)}',
    F + '${f(1 // 0)}',
    F + '${not: f(0)}${exists: f(0)}${exists: nope(0)}${string:a${f(1)}b}',
    F + '<p tal:content="structure: f(\'<b>\')"/>',
    F + '${upper: f("a") + d.k}${raw: f(d["k"])}',
    F + '${both: f(3)}${both: upper: f("a") + d.k}${both: both: f(4)}',
    # In statements.
    F + '<p tal:condition="f(0)">no</p><i tal:repeat="i f([1, 2])">${f(i)}</i><b tal:attributes="c f(6)"/>',
    F + '<p tal:on-error="string:E ${f(2)}">${1 // 0}</p>',
    # Each macro and slot fill is a function of its own.
    '<b metal:define-macro="m">${f()}</b>' + F,
    F + '<b metal:define-macro="m">${f()}</b>',
    '<b metal:define-macro="m">' + F + '${f(1)}</b>${f(2) | "out"}',
    SLOTS + F + FILL.format('${f(1)}<?python def h(): return f(2) ?>${h()}') + '${h() | "gone"}',
    SLOTS + F + FILL.format('${both: f(1)}') + '${f(2)}',
    SLOTS + F + FILL.format('${f(1)}<?python def f(): return 2 ?>${f()}'),
]


@pytest.mark.parametrize('source', BLOCK_CASES)
def test_custom_types_see_what_a_code_block_defines(source: str) -> None:
    scope = {'d': {'k': 'K'}, 'x': 11}
    want = render(chameleon, source, scope, block_template(chameleon))
    got = render(chameleon_rs, source, scope, block_template(chameleon_rs))
    assert got == want


def test_a_block_and_custom_types_render_again() -> None:
    # Nothing one render leaves in its namespace reaches the next.
    template = block_template(chameleon_rs)('${f() | "unset"}' + F + '${both: f(x)}')
    first = template(x=1)
    assert first.startswith('unset')
    assert template(x=1) == first
    assert template(x=7) == first.replace('+1+1', '+1+7')


STATEMENTS = [
    # Beside a block whose names the type doesn't read, and with one it does.
    ('import math', '__n = 0\ndef bump(v):\n    nonlocal __n\n    __n += v\nbump({})\ntarget = __n'),
    ('def f(x): return x', '__n = 0\ndef bump(v):\n    nonlocal __n\n    __n += f(v)\nbump({})\ntarget = __n'),
    ('import math', 'if {} == 2: __v = 1\ntarget = __v'),
    ('def f(x): return x', 'if f({}) == 2: __v = 1\ntarget = __v'),
    # It binds the block's name itself.
    ('def f(x): return x', '__old = f\ndef f(x): return __old(x) + 1\ntarget = f({})'),
    ('def f(x): return x', 'try: f(1 // 0)\nexcept ZeroDivisionError as f: target = str(f)'),
    # Its functions and classes see the block's names.
    ('def f(x): return x', 'class C:\n    def m(self): return f({})\ntarget = C().m()'),
    ('def f(x): return x', 'target = [(lambda v: v)(f(__i)) for __i in (1, 2)]'),
]


@pytest.mark.parametrize(('block', 'statements'), STATEMENTS)
def test_statements_of_a_custom_type_beside_a_block(block: str, statements: str) -> None:
    def template_class(engine: Any) -> Any:
        class Type:
            def __init__(self, expression: str) -> None:
                self.source = statements.format(expression.strip())

            def __call__(self, target: Any, engine_: Any) -> Any:
                body = ast.parse(self.source).body
                for node in ast.walk(ast.Module(body, [])):
                    if isinstance(node, ast.Name) and node.id == 'target':
                        node.id = target.id
                return body

        class Template(engine.PageTemplate):
            expression_types: ClassVar[dict[str, Any]] = {**engine.PageTemplate.expression_types, 'type': Type}

        return Template

    source = f'<?python {block} ?>${{type: 1}}'
    want = render(chameleon, source, {}, template_class(chameleon))
    got = render(chameleon_rs, source, {}, template_class(chameleon_rs))
    if want[0] == 'raise':
        # The message names the engine's own target.
        want, got = want[:2], got[:2]
    assert got == want


BUILTIN_CALLS = [
    ('def f(): return 3', 'str(value)'),
    ('def f(): return 3', 'eval(value)'),
    ('def f(): return 3', "'f' in locals()"),
    ('def f(): return 3', "'f' in vars()"),
    ('def f(): return 3', "'f' in dir()"),
    ('def str(x): return "own"', 'str(value)'),
    ('str = lambda x: "own"', 'str(value)'),
]


@pytest.mark.parametrize(('block', 'call'), BUILTIN_CALLS)
def test_builtins_a_custom_type_calls_after_a_block(block: str, call: str) -> None:
    # `template()` makes them `Builtin` nodes, bare names of Chameleon's render function.
    def template_class(engine: Any) -> Any:
        class Type(engine.tales.PythonExpr):
            def translate(self, expression: str, target: Any) -> Any:
                value = ast.Name('__value', ast.Load())
                last = engine.codegen.template(f'target = {call}', target=target, value=value)
                return super().translate(expression, ast.Name('__value', ast.Store())) + last

        class Template(engine.PageTemplate):
            expression_types: ClassVar[dict[str, Any]] = {**engine.PageTemplate.expression_types, 'type': Type}

        return Template

    source = f'<?python {block} ?>${{type: "f()"}}'
    want = render(chameleon, source, {}, template_class(chameleon))
    assert render(chameleon_rs, source, {}, template_class(chameleon_rs)) == want


def test_a_render_with_a_block_leaves_nothing_for_the_collector() -> None:
    class Data: ...

    template = block_template(chameleon_rs)('<?python from math import floor as f ?>${both: 1 if x else 2}')
    template(x=Data())
    data = Data()
    alive = weakref.ref(data)
    gc.collect()
    gc.disable()
    try:
        template(x=data)
        del data
        assert alive() is None
    finally:
        gc.enable()
