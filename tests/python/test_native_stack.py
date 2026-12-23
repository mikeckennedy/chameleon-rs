"""Native stack depth: a template nested too deep, in its source, its expressions or its data, raises
`RecursionError` on a stack of any size. An overflow would kill the process (SIGSEGV, SIGBUS)."""

from __future__ import annotations

import sys
import textwrap
import threading
from pathlib import Path
from typing import Any

import chameleon
import chameleon_rs
import pytest
from fresh_python import run_python


def main_on_a_small_stack(code: str, stack_kib: int, *args: str) -> str:
    """What the `main` that `code` defines prints, on a thread with a stack of `stack_kib` KiB in an
    interpreter of its own."""
    thread = f"""
import threading
threading.stack_size({stack_kib} * 1024)
thread = threading.Thread(target=main)
thread.start()
thread.join()
"""
    result = run_python(textwrap.dedent(code) + thread, *args)
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout.strip()


# -- Renders nested through Python -----------------------------------------------------------


@pytest.mark.parametrize('stack_kib', [512, 1024, 2048])
def test_renders_nested_through_python_raise_recursion_error_on_small_stacks(stack_kib: int) -> None:
    # An object whose `__html__` renders a template showing its children, nested as deep as the data
    # (a reply thread). Before CPython 3.14 only Python frames are counted, so without a check of
    # our own a 2 MiB thread overflows at about 270 levels (SIGBUS).
    output = main_on_a_small_stack(
        """
        import sys
        from chameleon_rs import PageTemplate

        sys.setrecursionlimit(100_000)
        page = PageTemplate('<div>${child}</div>')

        class Node:
            def __init__(self, child):
                self.child = child

            def __html__(self):
                return page.render(child=self.child)

        def main():
            # (Deep enough for any of these stacks; a much deeper chain of objects overflows
            # CPython's own deallocation on a small stack, with or without a render.)
            node = 'leaf'
            for _ in range(1_000):
                node = Node(node)
            try:
                node.__html__()
            except RecursionError:
                print('recursion error')
        """,
        stack_kib,
    )
    assert output == 'recursion error'


def test_shallow_nesting_through_python_still_renders_on_a_small_stack() -> None:
    output = main_on_a_small_stack(
        """
        from chameleon_rs import PageTemplate

        page = PageTemplate('<i>${child}</i>')

        class Node:
            def __init__(self, child):
                self.child = child

            def __html__(self):
                return page.render(child=self.child)

        def main():
            node = 'x'
            for _ in range(20):
                node = Node(node)
            print(node.__html__().count('<i>'))
        """,
        512,
    )
    assert output == '20'


# -- Nested elements and expressions ---------------------------------------------------------


DEEP_SHAPES = {
    'elements': lambda n: '<div>' * n + 'x' + '</div>' * n,
    'tal': lambda n: '<div tal:condition="1">' * n + 'x' + '</div>' * n,
    'not': lambda n: '${' + 'not:' * n + '1}',
    'string': lambda n: '${string:' * n + 'x' + '}' * n,
    'string-attr': lambda n: '<p tal:attributes="a ' + 'string:${' * n + 'x' + '}' * n + '"/>',
    'sum': lambda n: '${' + '+'.join(['1'] * n) + '}',
    'attribute': lambda n: '${x' + '.real' * n + '}',
}


@pytest.mark.parametrize('stack', [256, 2048], ids=['256K', '2M'])
@pytest.mark.parametrize('shape', DEEP_SHAPES)
def test_deep_nesting_is_a_recursion_error_not_a_crash(shape: str, stack: int) -> None:
    # Security: a native stack overflow kills the process (SIGSEGV); Chameleon raises
    # RecursionError. In a subprocess, on a 2 MiB thread (Rust's default, servers' worker
    # threads) and a small one (what's left matters, not only what a compile used): every
    # depth either compiles or raises.
    output = main_on_a_small_stack(
        f"""
        import sys
        import chameleon_rs
        sys.path.insert(0, {str(Path(__file__).parent)!r})
        from test_native_stack import DEEP_SHAPES

        def main():
            results = []
            for n in (300, 3000, 100_000):
                try:
                    chameleon_rs.PageTemplate(DEEP_SHAPES[{shape!r}](n))(x=1)
                    results.append('ok')
                except RecursionError:
                    results.append('RecursionError')
            print(results)
        """,
        stack,
    )
    assert output.endswith("'RecursionError']"), output


@pytest.mark.parametrize('shape', DEEP_SHAPES)
def test_nesting_chameleon_compiles_compiles_here_too(shape: str) -> None:
    # Chameleon's own limit at the default recursion limit is 121-321 levels by shape.
    source = DEEP_SHAPES[shape](330 if shape in {'not'} else 250 if shape in {'string', 'string-attr', 'sum'} else 165)
    chameleon_rs.PageTemplate(source)(x=1)


@pytest.mark.parametrize('stack_kib', [512, 1024])
def test_a_deep_fill_slot_body_compiles_or_raises_on_a_small_stack(stack_kib: int) -> None:
    # The fill-slot body is copied when it is compiled. The copy recurses too, so it must also stop
    # before a small stack ends, just under the compile's own nesting limit.
    output = main_on_a_small_stack(
        """
        from chameleon_rs import PageTemplate

        def main():
            for depth in range(40, 400, 10):
                inner = '<b tal:condition="1" tal:attributes="x 1">' * depth + 'x' + '</b>' * depth
                body = (
                    '<div metal:define-macro="m"><p metal:define-slot="s"/></div>'
                    '<div metal:use-macro="template.macros[\\'m\\']">'
                    f'<p metal:fill-slot="s">{inner}</p></div>'
                )
                try:
                    PageTemplate(body).render()
                except RecursionError:
                    pass
            print('done')
        """,
        stack_kib,
    )
    assert output == 'done'


@pytest.mark.parametrize('stack_kib', [256, 512, 1024])
def test_elements_with_many_attributes_compile_or_raise_on_a_small_stack(stack_kib: int) -> None:
    # An element with many attributes is a dozen nodes deep in the compiled tree, and the stages
    # after the build walk it too: 90 such elements pass the build on a 512 KiB stack and can
    # overflow it later (SIGBUS).
    output = main_on_a_small_stack(
        """
        from chameleon_rs import PageTemplate

        attributes = (
            'tal:define="a 1" tal:condition="a" tal:repeat="i [1]" tal:attributes="x a" '
            'tal:omit-tag="not a" tal:on-error="string:e" i18n:domain="d" i18n:context="c" '
            'i18n:target="string:en" tal:switch="a" i18n:translate="" title="${a}"'
        )

        def main():
            outcomes = set()
            for depth in range(10, 280, 3):
                body = f'<div {attributes}>' * depth + 'x' + '</div>' * depth
                try:
                    PageTemplate(body).render()
                    outcomes.add('rendered')
                except RecursionError:
                    outcomes.add('too deep')
                except MemoryError:
                    # CPython's own guard, with little stack left: "Parser stack overflowed".
                    outcomes.add('too deep')
            print(sorted(outcomes))
        """,
        stack_kib,
    )
    assert output == "['rendered', 'too deep']"


@pytest.mark.parametrize('shape', ['a + ', 'not ', '-'])
@pytest.mark.parametrize('stack_kib', [192, 256, 384])
def test_an_expression_compiled_elsewhere_raises_on_a_small_stack(shape: str, stack_kib: int) -> None:
    # The compile's nesting budget is measured on the thread that compiles. The deepest expression
    # it allows must raise, not overflow, when a worker thread with a smaller stack renders it.
    output = main_on_a_small_stack(
        f"""
        from chameleon_rs import PageTemplate

        pages = []
        for depth in range(50, 2000, 50):
            try:
                pages.append(PageTemplate('<p>${{' + {shape!r} * depth + 'a}}</p>'))
            except RecursionError:
                break

        def main():
            for page in pages:
                try:
                    page.render(a=1)
                except RecursionError:
                    pass
            print('done')
        """,
        stack_kib,
    )
    assert output == 'done'


def test_the_element_parser_api_raises_on_deep_nesting() -> None:
    # An unguarded recursive conversion of its tree overflows the native stack (SIGBUS).
    result = run_python("""
        from chameleon_rs.tokenize import iter_xml
        from chameleon_rs.parser import ElementParser

        source = '<div>' * 100_000 + '</div>' * 100_000
        try:
            list(ElementParser(iter_xml(source), {'xmlns': 'http://www.w3.org/XML/1998/namespace'}))
            print('ok')
        except RecursionError:
            print('RecursionError')
    """)
    assert (result.returncode, result.stdout.strip()) == (0, 'RecursionError'), result.stderr[-2000:]


def test_ordinary_templates_compile_on_a_small_thread_stack() -> None:
    # The stack check needs only a little left: Chameleon compiles these on 128 KiB threads on
    # macOS, the wheels on 144 (their frames are larger than a development build's). On Linux the C
    # library takes part of a thread's stack.
    source = '<div tal:repeat="i items"><p tal:content="i" class="${i}">x</p></div>' * 20
    source = '<div>' * 20 + source + '${len(items)}' + '</div>' * 20
    results: list[Any] = []

    def run() -> None:
        try:
            results.append(chameleon_rs.PageTemplate(source)(items=[1, 2]))
        except BaseException as e:  # noqa: BLE001 - reported below
            results.append(e)

    old = threading.stack_size((144 if sys.platform == 'darwin' else 192) * 1024)
    try:
        thread = threading.Thread(target=run)
        thread.start()
        thread.join()
    finally:
        threading.stack_size(old)
    assert isinstance(results[0], str), results[0]
    assert results[0] == chameleon.PageTemplate(source)(items=[1, 2])


# -- CPython's own parser and compiler -------------------------------------------------------


DEEP_SOURCES = {
    'parentheses': '${' + '(' * 190 + '1' + ')' * 190 + '}',
    'lists': '${' + '[' * 95 + ']' * 95 + '}',
    'negation': '${' + '-' * 5900 + '1}',
    'lambda': '${(' + 'lambda:' * 1000 + '1)}',
    'conditional': '${' + '1 if 1 else ' * 5900 + '1}',
    'code block': '<?python x = ' + '-' * 5900 + '1 ?>',
    'code block sum': '<?python x = ' + '+'.join(['y'] * 5900) + ' ?>',
    'fallback': '${[' + '+'.join(['x'] * 900) + ' for _ in "a"]}',
    'constants': '${' + '+'.join(['1'] * 900) + '}',
    # Compiled twice: the tree is refused, and then its source.
    'refused tree': '${(z := ' + '+'.join(['y'] * 480) + ')}',
}


def compile_on_a_small_stack(source: str, stack_kib: int, recursion_limit: int) -> str:
    """'ok' or the error's name."""
    output = main_on_a_small_stack(
        """
        import sys
        import chameleon_rs

        sys.setrecursionlimit(int(sys.argv[2]))

        def main():
            try:
                chameleon_rs.PageTemplate(sys.argv[1])
                print('ok')
            except (RecursionError, MemoryError, SyntaxError, chameleon_rs.exc.TemplateError) as e:
                print(type(e).__name__)
        """,
        stack_kib,
        source,
        str(recursion_limit),
    )
    assert output
    return output


# 4,224 KiB: just over the most stack the compile asks for.
@pytest.mark.parametrize('recursion_limit', [1000, 20_000])
@pytest.mark.parametrize('kib', [192, 256, 512, 2048, 4224])
@pytest.mark.parametrize('source', DEEP_SOURCES.values(), ids=DEEP_SOURCES)
def test_deep_python_does_not_overflow_a_small_stack(source: str, kib: int, recursion_limit: int) -> None:
    # Before 3.14, CPython's parser and compiler recurse to a fixed depth whatever stack is left:
    # `ast.parse` of these can kill the process on a small thread (Chameleon's too).
    compile_on_a_small_stack(source, kib, recursion_limit)


def test_a_few_parentheses_compile_on_a_small_stack() -> None:
    assert compile_on_a_small_stack('${' + '(' * 40 + '1' + ')' * 40 + '}', 192, 1000) == 'ok'


# -- Dropping an expression tree -------------------------------------------------------------


def test_a_deep_expression_tree_is_freed_and_collected_on_a_small_stack() -> None:
    # Any thread may drop an expression tree as deep as the compile allows, or traverse it in the
    # collector, so neither may recurse: 64 KiB is too little (SIGBUS). (Some systems have no thread
    # that small: 128 KiB is the least on Linux aarch64.)
    for mode in ('drop', 'collect'):
        result = run_python(f"""
            import gc, os, threading
            from chameleon_rs._native import Program
            depth = 1
            while True:
                try:
                    Program('<p>${{%s}}</p>' % ('string:${{' * (depth * 2) + 'x' + '}}' * (depth * 2)))
                except RecursionError:
                    break
                depth *= 2
            low, high = depth // 2, depth * 2
            while high - low > 1:
                mid = (low + high) // 2
                try:
                    Program('<p>${{%s}}</p>' % ('string:${{' * mid + 'x' + '}}' * mid))
                    low = mid
                except RecursionError:
                    high = mid
            holder = [Program('<p>${{%s}}</p>' % ('string:${{' * low + 'x' + '}}' * low))]
            threading.stack_size(max(64 * 1024, os.sysconf('SC_THREAD_STACK_MIN')))
            def work():
                holder.clear() if {mode!r} == 'drop' else gc.collect()
            thread = threading.Thread(target=work)
            thread.start()
            thread.join()
            print('ok', low)
        """)
        assert result.returncode == 0, (mode, result.returncode, result.stderr)
        assert result.stdout.startswith('ok'), result.stdout
