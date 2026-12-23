"""The promise of `docs-source/user_guide/stability.qmd`: no public name, argument or default goes away or
changes in a 1.x release. `public_api.json` records what that covers: every name in a public
module's `__all__`, and Chameleon's own names in the modules of `SHARED`. A new name or optional
argument is fine, and is recorded (the test asks for it) with:

    venv/bin/python tests/python/test_public_api.py
    temp/venv-robyn/bin/python tests/python/test_public_api.py    # chameleon_rs.robyn, where venv has no Robyn

which only adds. Editing or removing a recorded entry is a breaking change: 2.0.
"""

import importlib
import importlib.util
import inspect
import json
import os
import typing
from pathlib import Path
from typing import Any, Optional

import pytest

RECORD = Path(__file__).with_name('public_api.json')
MODULES = {
    'chameleon_rs': None,
    'chameleon_rs.compat': None,
    'chameleon_rs.fastapi': 'fastapi',
    'chameleon_rs.flask': 'flask',
    'chameleon_rs.litestar': 'litestar',
    'chameleon_rs.partials': None,
    'chameleon_rs.robyn': 'robyn',
    'chameleon_rs.shadow': None,
    'chameleon_rs.starlette': 'starlette',
    'chameleon_rs.tales': None,
    'chameleon_rs.template': None,
    'chameleon_rs.web': None,
}
# Modules Chameleon has too, without an `__all__`: what is public in them is what Chameleon
# defines there. Its parser and code generator (`parser`, `compiler`, `codegen`, ...) are not
# promised, but for the one name the guide uses.
SHARED = ('config', 'exc', 'i18n', 'loader', 'tal', 'types', 'utils', 'zpt.loader', 'zpt.template')
MODULES |= dict.fromkeys(f'chameleon_rs.{name}' for name in (*SHARED, 'codegen'))
CODEGEN = ['template']

# `offload=True` may change or go.
EXPERIMENTAL = {'offload'}
OPERATORS = ('__call__', '__contains__', '__getitem__', '__html__', '__iter__', '__len__')
# Exceptions whose attributes are set when they are made: what to make them with.
INSTANCES: dict[str, tuple[Any, ...]] = {'ErrorPage': ('error.pt', 500), 'NotFound': ()}
# These change the class attributes' values.
ENVIRONMENT = ('CHAMELEON_DEBUG', 'CHAMELEON_RELOAD', 'CHAMELEON_STRICT_TAGS')

type Parameters = list[list[Optional[str]]]
"""Each parameter's name, kind and default (its `repr`; `None` when it has none)."""


def parameters(obj: Any) -> Optional[Parameters]:
    if inspect.isbuiltin(obj) and not (obj.__module__ or '').startswith('chameleon_rs'):
        return None  # Python's own (`tales.match_prefix`): not every version describes it.
    try:
        signature = inspect.signature(obj)
    except (TypeError, ValueError):
        return None
    empty = inspect.Parameter.empty
    # An object's default `repr` holds its address.
    return [
        [p.name, p.kind.name, None if p.default is empty else repr(p.default).split(' at 0x')[0]]
        for p in signature.parameters.values()
        if p.name not in EXPERIMENTAL
    ]


def value(obj: Any) -> Optional[str]:
    """A class attribute's value, when it is a plain one."""
    return repr(obj) if obj is None or type(obj) in (bool, int, str) else None


def describe(name: str, obj: Any) -> dict[str, Any]:
    if typing.is_typeddict(obj):
        return {'attributes': dict.fromkeys(sorted(obj.__required_keys__ | obj.__optional_keys__))}
    if not inspect.isclass(obj):
        if not callable(obj):
            return {}
        return {'call': parameters(obj), 'coroutine': inspect.iscoroutinefunction(obj)}
    ours = [c for c in obj.__mro__ if c.__module__.startswith('chameleon_rs')]
    names = sorted({n for c in ours for n in vars(c) if not n.startswith('_') or n in OPERATORS})
    methods = {n: parameters(getattr(obj, n)) for n in names if callable(getattr(obj, n, None))}
    attributes = {n: value(getattr(obj, n, None)) for n in names if n not in methods}
    if name in INSTANCES:
        attributes |= dict.fromkeys(sorted(vars(obj(*INSTANCES[name]))))
    found: dict[str, Any] = {'attributes': attributes, 'methods': methods}
    found['coroutines'] = [n for n in methods if inspect.iscoroutinefunction(getattr(obj, n))]
    if any('__init__' in vars(c) for c in ours):
        found['call'] = parameters(obj)
    if issubclass(obj, BaseException):
        found['bases'] = [c.__name__ for c in obj.__mro__[1:-1]]
    return found


def chameleons(module: str) -> Optional[list[str]]:
    """The names Chameleon defines in `module`, or `None` where Chameleon isn't installed (or
    `compat.install()` stands in for it)."""
    from chameleon_rs import compat

    if compat.installed() or importlib.util.find_spec('chameleon') is None:
        return None
    theirs = importlib.import_module(module.replace('chameleon_rs', 'chameleon', 1))
    return [
        name
        for name, obj in vars(theirs).items()
        if not name.startswith('_')
        and name != 'TYPE_CHECKING'
        # `config`'s settings are constants; the rest is what reading the environment leaves behind.
        and (name.isupper() or not module.endswith('.config'))
        and not inspect.ismodule(obj)
        and getattr(obj, '__module__', theirs.__name__) == theirs.__name__
    ]


def current(module: str, recorded: dict[str, Any]) -> dict[str, Any]:
    imported = importlib.import_module(module)
    if module == 'chameleon_rs.codegen':
        names = CODEGEN
    elif module.removeprefix('chameleon_rs.') in SHARED:
        names = [n for n in {*recorded, *(chameleons(module) or ())} if hasattr(imported, n)]
    else:
        names = imported.__all__
    found = {name: describe(name, getattr(imported, name)) for name in sorted(names)}
    if module == 'chameleon_rs':
        # What `configure()` returns, whose attributes the guide lists.
        from chameleon_rs._settings import Settings

        found['configure()'] = {'attributes': dict.fromkeys(sorted(Settings.__slots__))}
    return found


def changed(old: Optional[Parameters], new: Optional[Parameters], takes_data: bool = True) -> Optional[str]:
    """What a caller of the recorded signature would notice, or `None`. `takes_data`: a `**`
    parameter holds template variables, so a new named one takes a variable away."""
    if old is None or new is None:
        return None if old is None else 'its signature is gone'
    now = {p[0]: p for p in new}
    variable = [p[1] for p in new if str(p[1]).startswith('VAR_')]
    for p in old:
        name, kind, default = p
        if str(kind).startswith('VAR_'):
            if kind not in variable:
                return f'it no longer takes any {kind}'
            continue
        same = [p, [name, 'POSITIONAL_OR_KEYWORD', default]] if kind == 'KEYWORD_ONLY' else [p]
        if now.get(name) not in same:
            return f'parameter {name!r} was {p[1:]}, is {now[name][1:] if name in now else "gone"}'
    positional = ('POSITIONAL_ONLY', 'POSITIONAL_OR_KEYWORD')
    before = [p[0] for p in old if p[1] in positional]
    if [p[0] for p in new if p[1] in positional][: len(before)] != before:
        return f'the positional parameters no longer start with {before}'
    known = {p[0] for p in old}
    added = [p for p in new if p[0] not in known and not str(p[1]).startswith('VAR_')]
    if required := [p[0] for p in added if p[2] is None]:
        return f'new required parameters {required}'
    if takes_data and added and any(p[1] == 'VAR_KEYWORD' for p in old):
        return f'new parameters {[p[0] for p in added]}: a template variable of that name no longer arrives'
    return None


def problems(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    found = []
    for name, was in old.items():
        if name not in new:
            found.append(f'{name} is gone')
            continue
        now = new[name]
        is_class = 'methods' in was
        if why := changed(was.get('call'), now.get('call'), takes_data=not is_class):
            found.append(f'{name}: {why}')
        if was.get('coroutine') and not now.get('coroutine'):
            found.append(f'{name} is no longer a coroutine function')
        found += [
            f'{name}.{m} is no longer a coroutine function'
            for m in was.get('coroutines', ())
            if m not in now.get('coroutines', ())
        ]
        for attribute, default in was.get('attributes', {}).items():
            if attribute not in now.get('attributes', {}):
                found.append(f'{name}.{attribute} is gone')
            elif default is not None and now['attributes'][attribute] != default:
                found.append(f'{name}.{attribute} was {default}, is {now["attributes"][attribute]}')
        found += [f'{name} is no longer a {b}' for b in was.get('bases', ()) if b not in now.get('bases', ())]
        for method, signature in was.get('methods', {}).items():
            if method not in now.get('methods', {}):
                found.append(f'{name}.{method} is gone')
            elif why := changed(signature, now['methods'][method]):
                found.append(f'{name}.{method}: {why}')
    return found


@pytest.mark.skipif(any(os.environ.get(name) for name in ENVIRONMENT), reason='CHAMELEON_* changes defaults')
@pytest.mark.parametrize('module', MODULES)
def test_nothing_public_went_away(module: str) -> None:
    if framework := MODULES[module]:
        pytest.importorskip(framework)
    recorded = json.loads(RECORD.read_text())[module]
    now = current(module, recorded)
    assert problems(recorded, now) == []
    # Unrecorded, an addition could be broken by a later release without anyone noticing.
    assert now == recorded, 'new public names or arguments: record them (this file says how)'


def test_the_comparison_notices() -> None:
    def old(a: int, b: int = 1, *, c: int = 2) -> None: ...
    def same(a: int, b: int = 1, d: int = 3, c: int = 2, *, e: int = 4) -> None: ...
    def gone(a: int, b: int = 1) -> None: ...
    def default(a: int, b: int = 5, *, c: int = 2) -> None: ...
    def order(b: int = 1, a: int = 0, *, c: int = 2) -> None: ...
    def required(a: int, b: int = 1, *, c: int = 2, e: int) -> None: ...

    was = parameters(old)
    assert changed(was, parameters(same)) is None
    for new in (gone, default, order, required):
        assert changed(was, parameters(new)) is not None

    def render(name: str, **data: Any) -> None: ...
    def renamed(name: str, **model: Any) -> None: ...
    def headers(name: str, headers: Any = None, **data: Any) -> None: ...

    was = parameters(render)
    assert changed(was, parameters(renamed)) is None
    assert changed(was, parameters(headers)) is not None
    assert changed(was, parameters(headers), takes_data=False) is None


def test_what_a_class_promises() -> None:
    class Page:
        strict = False

        def __call__(self, **data: Any) -> str:
            return ''

        async def later(self) -> None: ...

    class Broken:
        strict = True

        def later(self) -> None: ...

    class Smaller:
        pass

    Page.__module__ = Broken.__module__ = Smaller.__module__ = 'chameleon_rs.made_up'
    was = {'Page': describe('Page', Page)}
    assert problems(was, was) == []
    assert problems(was, {'Page': describe('Page', Broken)}) == [
        'Page.later is no longer a coroutine function',
        'Page.strict was False, is True',
        'Page.__call__ is gone',
    ]
    assert len(problems(was, {'Page': describe('Page', Smaller)})) == 4


if __name__ == '__main__':
    if any(os.environ.get(name) for name in ENVIRONMENT):
        raise SystemExit(f'unset {", ".join(ENVIRONMENT)} first: they change defaults')
    record = json.loads(RECORD.read_text()) if RECORD.exists() else {}
    for module, framework in MODULES.items():
        if framework is not None and importlib.util.find_spec(framework) is None:
            print(f'{module}: {framework} is not installed, left as recorded')
            continue
        now = current(module, record.get(module, {}))
        broken = problems(record.get(module, {}), now)
        if broken:
            raise SystemExit(f'{module}: breaking changes, not recorded:\n  ' + '\n  '.join(broken))
        record[module] = now
    RECORD.write_text(json.dumps(record, indent=1, sort_keys=True) + '\n')
    print(f'recorded {sum(map(len, record.values()))} names')
