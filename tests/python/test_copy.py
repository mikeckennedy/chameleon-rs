"""`copy.copy()` and `copy.deepcopy()` of templates, loaders and macros (issue #30)."""

import copy
import gc
import os
import pickle
import sys
import threading
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType
from typing import Any

import chameleon
import chameleon_rs
import pytest
from chameleon_rs import PageTemplate, PageTemplateFile

PAGE = '<div><b metal:define-macro="m">${x}</b><i metal:use-macro="template.macros[\'m\']"/></div>'
FILE_PAGE = PAGE + '<u metal:use-macro="load: part.pt"/>'

BUILD: dict[str, Callable[[ModuleType, str], Any]] = {
    'string': lambda engine, folder: engine.PageTemplate(PAGE),
    'text': lambda engine, folder: engine.PageTextTemplate('a ${x}'),
    'file': lambda engine, folder: engine.PageTemplateFile(f'{folder}/page.pt'),
    'reloading file': lambda engine, folder: engine.PageTemplateFile(f'{folder}/page.pt', auto_reload=True),
    'text file': lambda engine, folder: engine.PageTextTemplateFile(f'{folder}/part.pt', encoding='utf-8'),
    'from a loader': lambda engine, folder: engine.PageTemplateLoader(folder)['page.pt'],
}


@pytest.fixture
def folder(tmp_path: Path) -> str:
    (tmp_path / 'page.pt').write_text(FILE_PAGE)
    (tmp_path / 'part.pt').write_text('<u>part ${x}</u>')
    return str(tmp_path)


@pytest.mark.parametrize('rendered', [False, True])
@pytest.mark.parametrize('copier', [copy.copy, copy.deepcopy])
@pytest.mark.parametrize('kind', BUILD)
def test_a_copy_renders_as_chameleons_does(
    folder: str, kind: str, copier: Callable[[Any], Any], rendered: bool
) -> None:
    results = []
    for engine in (chameleon, chameleon_rs):
        template = BUILD[kind](engine, folder)
        if rendered:
            template(x=1)
        copied = copier(template)
        assert type(copied) is type(template)
        assert copied is not template
        # A deep copy's `macros` are its own, a shallow copy's the original's.
        owner = copied if copier is copy.deepcopy else template
        assert copied.macros.template is owner
        results.append((template(x='<1>'), copied(x='<2>'), copied.macros.names))
    assert results[0] == results[1]


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_a_loader_with_loaded_templates(folder: str, engine: ModuleType) -> None:
    loader = engine.PageTemplateLoader(folder)
    template = loader['page.pt']
    template(x=1)
    copied = copy.deepcopy(loader)
    assert copied['page.pt'] is not template
    assert copied['page.pt'] is copied['page.pt']
    assert copied['page.pt'](x=2) == template(x=2)


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_the_copy_and_the_original_change_apart(folder: str, engine: ModuleType) -> None:
    template = engine.PageTemplate('old ${x}')
    copied = copy.deepcopy(template)
    copied.write('new ${x}')
    assert (template(x=1), copied(x=1)) == ('old 1', 'new 1')

    file_template = engine.PageTemplateFile(f'{folder}/page.pt', auto_reload=True)
    before = file_template(x=1)
    copied = copy.deepcopy(file_template)
    copied.filename = f'{folder}/part.pt'
    assert (file_template(x=1), copied(x=1)) == (before, '<u>part 1</u>')


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_both_reload_a_changed_file(folder: str, engine: ModuleType) -> None:
    path = Path(folder, 'part.pt')
    template = engine.PageTemplateFile(str(path), auto_reload=True)
    template(x=1)
    copied = copy.deepcopy(template)
    path.write_text('changed ${x}')
    os.utime(path, (1, 1))
    assert (template(x=1), copied(x=2)) == ('changed 1', 'changed 2')


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_what_the_class_has_is_not_copied(engine: ModuleType) -> None:
    class Handler:
        def __init__(self) -> None:
            self.lock = threading.Lock()  # can't be copied

        def __call__(self, error: BaseException) -> None: ...

    class Template(engine.PageTemplate):  # type: ignore[name-defined, misc]
        extra_builtins = {'os': os}  # noqa: RUF012 - nor can a module
        on_error_handler = Handler()

    template = Template('${os.sep}${x}')
    # Both kinds of defaults are cached, handler included.
    template(x=1)
    template.render(encoding='utf-8', x=1)
    assert copy.deepcopy(template)(x=2) == f'{os.sep}2'


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_builtins_of_a_deep_copy(engine: ModuleType) -> None:
    # Part of the compiled function in Chameleon, so they stay the original's until the copy is
    # compiled again.
    template = engine.PageTemplate('${seen.extend([template, macros.template])}')
    copied = copy.deepcopy(template)
    seen: list[Any] = []
    copied(seen=seen)
    assert seen[0] is template
    assert seen[1] is template
    copied.write('${seen.extend([template, macros.template])}')
    copied(seen=seen)
    assert seen[2] is copied
    assert seen[3] is copied


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_an_error_shows_values_as_the_copy_does(engine: ModuleType) -> None:
    template = engine.PageTemplate('${1 // x}')
    copied = copy.deepcopy(template)
    copied.value_repr = lambda value: 'OWN REPR'
    with pytest.raises(ZeroDivisionError) as error:
        copied(x=0)
    assert 'OWN REPR' in str(error.value)
    with pytest.raises(ZeroDivisionError) as error:
        template(x=0)
    assert 'OWN REPR' not in str(error.value)


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_macros_in_a_copied_model(engine: ModuleType) -> None:
    layout = engine.PageTemplate(PAGE)
    page = engine.PageTemplate('<i metal:use-macro="macro"/><i metal:use-macro="macros[\'m\']"/>')
    model = copy.deepcopy({'macro': layout.macros['m'], 'macros': layout.macros})
    assert page(x=1, **model) == '<b>1</b><b>1</b>'
    # Macros copied on their own bring a template that has them.
    assert model['macros'].template is not layout
    assert model['macros'].template.macros is model['macros']


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_settings_on_the_instance(engine: ModuleType) -> None:
    # A render function, as pyramid_chameleon sets for `page#macro.pt`.
    template = engine.PageTemplate(PAGE)
    template._render = template.macros['m'].include
    assert copy.deepcopy(template)(x=1) == '<b>1</b>'

    marker = engine.PageTemplate.default_marker
    template = engine.PageTemplate('<a tal:content="default">text</a>', default_marker=marker)
    assert copy.deepcopy(template)() == '<a>text</a>'


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_subclasses_with_a_state_of_their_own(folder: str, engine: ModuleType) -> None:
    class Slots(engine.PageTemplateFile):  # type: ignore[name-defined, misc]
        __slots__ = ('note',)

    class State(engine.PageTemplateFile):  # type: ignore[name-defined, misc]
        def __getstate__(self) -> dict[str, Any]:
            return {**self.__dict__, 'note': 'state'}

    template = Slots(f'{folder}/page.pt')
    template.note = ['slot']
    expected = template(x=1)
    copied = copy.deepcopy(template)
    assert copied.note == ['slot']
    assert copied.note is not template.note
    assert copied(x=1) == expected

    template = State(f'{folder}/page.pt')
    template(x=1)
    copied = copy.deepcopy(template)
    assert (copied.note, copied(x=1)) == ('state', expected)


@pytest.mark.parametrize('rendered', [False, True])
def test_partials_of_a_copy_are_found_from_the_copy(tmp_path: Path, rendered: bool) -> None:
    (tmp_path / 'page.pt').write_text('${render_partial("card.pt", x=x)}')
    (tmp_path / 'card.pt').write_text('card ${x}')
    chameleon_rs.configure(partial_search='caller')
    try:
        template = PageTemplateFile(str(tmp_path / 'page.pt'))
        if rendered:
            template(x=1)
        copied = copy.deepcopy(template)
        assert copied._partial_renderer.template is copied
        del template
        gc.collect()
        assert copied(x=2) == 'card 2'
    finally:
        chameleon_rs.clear()
    # The global one belongs to no template.
    assert copy.deepcopy(chameleon_rs.render_partial) is chameleon_rs.render_partial


@pytest.mark.parametrize('copier', [copy.copy, copy.deepcopy])
def test_a_copy_has_a_lock_of_its_own(folder: str, copier: Callable[[Any], Any]) -> None:
    template = PageTemplateFile(f'{folder}/part.pt')
    copied = copier(template)
    with template._lock, ThreadPoolExecutor(1) as pool:
        assert pool.submit(copied, x=1).result(timeout=30) == '<u>part 1</u>'


def test_an_uncompiled_copy_does_not_keep_the_original(folder: str) -> None:
    template = PageTemplateFile(f'{folder}/part.pt')
    original = weakref.ref(template)
    copied = copy.deepcopy(template)
    del template
    gc.collect()
    assert original() is None
    assert copied(x=1) == '<u>part 1</u>'


@pytest.mark.parametrize('copier', [copy.copy, copy.deepcopy])
def test_a_copy_waits_for_a_reload_on_another_thread(folder: str, copier: Callable[[Any], Any]) -> None:
    halfway = threading.Event()
    finish = threading.Event()

    class Slow(PageTemplateFile):
        def cook(self, body: str) -> None:
            super().cook(body)
            halfway.set()
            assert finish.wait(30)
            self.suffix = 'done'

    template = Slow(f'{folder}/part.pt')
    with ThreadPoolExecutor(2) as pool:
        render = pool.submit(template, x=1)
        assert halfway.wait(30)
        copying = pool.submit(copier, template)
        with pytest.raises(TimeoutError):
            copying.result(timeout=0.2)
        finish.set()
        copied = copying.result(timeout=30)
        assert render.result(timeout=30) == '<u>part 1</u>'
    assert copied.suffix == 'done'
    assert '_cooking' not in copied.__dict__
    assert copied(x=2) == '<u>part 2</u>'


@pytest.mark.parametrize('copier', [copy.copy, copy.deepcopy])
@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_a_copy_rendered_by_the_templates_own_cook(
    folder: str, engine: ModuleType, copier: Callable[[Any], Any]
) -> None:
    cooked = []

    class Preview(engine.PageTemplateFile):  # type: ignore[name-defined, misc]
        def cook(self, body: str) -> None:
            super().cook(body)
            cooked.append(self)
            self.preview = copier(self)(x='preview')

    template = Preview(f'{folder}/part.pt')
    assert template(x=1) == '<u>part 1</u>'
    assert template.preview == '<u>part preview</u>'
    # The copy is compiled already.
    assert cooked == [template]


@pytest.mark.parametrize('copier', [copy.copy, copy.deepcopy])
def test_cook_waiting_for_a_copy_on_another_thread(
    folder: str, copier: Callable[[Any], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr('chameleon_rs.template.COOK_WAIT', 0.1)

    class Waiting(PageTemplateFile):
        def cook(self, body: str) -> None:
            super().cook(body)
            with ThreadPoolExecutor(1) as pool:
                self.copied = pool.submit(copier, self).result(timeout=30)

    template = Waiting(f'{folder}/part.pt')
    assert template(x=1) == '<u>part 1</u>'
    assert template.copied(x=2) == '<u>part 2</u>'


@pytest.mark.parametrize('copier', [copy.copy, copy.deepcopy])
def test_two_cooks_that_copy_each_others_template(
    folder: str, copier: Callable[[Any], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr('chameleon_rs.template.COOK_WAIT', 0.1)
    both = threading.Barrier(2, timeout=30)

    class Pair(PageTemplateFile):
        other: Callable[[], Any]

        def cook(self, body: str) -> None:
            super().cook(body)
            both.wait()
            copier(self.other())

    one, two = Pair(f'{folder}/part.pt'), Pair(f'{folder}/part.pt')
    one.other, two.other = lambda: two, lambda: one
    with ThreadPoolExecutor(2) as pool:
        renders = [pool.submit(template, x=1) for template in (one, two)]
        assert [render.result(timeout=30) for render in renders] == ['<u>part 1</u>'] * 2


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_a_subclass_with_a_lock_of_its_own(engine: ModuleType) -> None:
    template = engine.PageTemplate('${x}')
    template._lock = threading.Condition()
    copied = copy.copy(template)
    assert copied._lock is template._lock
    assert copied(x=1) == '1'


@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_pickling_with_a_state_of_its_own(folder: str, engine: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    class Pickled(engine.PageTemplateFile):  # type: ignore[name-defined, misc]
        def __getstate__(self) -> dict[str, Any]:
            return {'path': self.filename, '_lock': None}

        def __setstate__(self, state: dict[str, Any]) -> None:
            self.__init__(state['path'])  # type: ignore[misc]

    Pickled.__qualname__ = 'Pickled'
    monkeypatch.setattr(sys.modules[__name__], 'Pickled', Pickled, raising=False)
    template = Pickled(f'{folder}/part.pt')
    template(x=1)
    assert pickle.loads(pickle.dumps(template))(x=2) == '<u>part 2</u>'


@pytest.mark.parametrize('copier', [copy.copy, copy.deepcopy])
@pytest.mark.parametrize('engine', [chameleon, chameleon_rs])
def test_a_macros_subclass(engine: ModuleType, copier: Callable[[Any], Any]) -> None:
    template = engine.PageTemplate(PAGE)

    class Same(type(template.macros)):  # type: ignore[misc]
        def __getitem__(self, name: str) -> Any:
            return super().__getitem__('m')

    template.macros = Same(template)
    template.macros.tag = ['tag']
    assert template.macros['any']
    macros = copier(template.macros)
    assert type(macros) is Same
    assert macros.tag == ['tag']
    assert macros['any']
    assert copier(template).macros['any']


def test_copies_while_other_threads_render_and_reload(tmp_path: Path) -> None:
    path = tmp_path / 'page.pt'
    names = [f'm{i}' for i in range(30)]
    source = ''.join(f'<b metal:define-macro="{name}">${{x}}</b>' for name in names)
    path.write_text(source)
    template = PageTemplateFile(str(path), auto_reload=True)
    expected = '<b>1</b>' * len(names)
    stop = threading.Event()

    def render() -> None:
        while not stop.is_set():
            assert template(x=1) == expected
            assert template.render(encoding='utf-8', x=1) == expected
            for name in names:
                template.macros[name]

    def reload() -> None:
        stamp = 1
        while not stop.is_set():
            stamp += 1
            os.utime(path, (stamp, stamp))

    with ThreadPoolExecutor(6) as pool:
        workers = [pool.submit(render) for _ in range(4)] + [pool.submit(reload)]
        try:
            for _ in range(300):
                assert copy.deepcopy(template)(x=1) == expected
                assert copy.copy(template)(x=1) == expected
        finally:
            stop.set()
        for worker in workers:
            worker.result(timeout=30)


def test_a_loader_copied_while_it_loads(folder: str) -> None:
    loader = chameleon_rs.PageTemplateLoader(folder)

    class Loading:
        """Deep-copied halfway through the registry, it loads another template."""

        def __deepcopy__(self, memo: dict[int, Any]) -> str:
            loader['page.pt']
            return 'copied'

    loader['part.pt']
    loader.registry['first',] = Loading()
    copied = copy.deepcopy(loader)
    assert copied.registry['first',] == 'copied'
    assert len(copied.registry) == 2
    assert len(loader.registry) == 3
    assert copied['page.pt'](x=1) == loader['page.pt'](x=1)


@pytest.mark.parametrize('copier', [copy.copy, copy.deepcopy])
def test_a_registry_copied_while_it_grows(folder: str, copier: Callable[[Any], Any]) -> None:
    registry = chameleon_rs.PageTemplateLoader(folder).registry
    stop = threading.Event()

    def grow() -> None:
        while not stop.is_set():
            for i in range(200):
                registry[str(i),] = i
            registry.clear()

    with ThreadPoolExecutor(1) as pool:
        growing = pool.submit(grow)
        try:
            for _ in range(5000):
                copied = copier(registry)
        finally:
            stop.set()
        growing.result(timeout=30)
    assert type(copied) is type(registry)
    assert copied is not registry


def test_a_compiled_template_is_shared_not_copied() -> None:
    template = PageTemplate(PAGE)
    program = template._compiled[0]
    assert copy.deepcopy(template)._compiled[0] is program
    assert copy.copy(program) is program
    include = template.macros['m'].include
    assert copy.copy(include) is include
    macro = template.macros['m']
    assert copy.copy(macro) is macro
