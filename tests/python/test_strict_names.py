"""Template names in the integrations' decorator and module APIs (`@template`, `render()`,
`response()`, `ErrorPage.template_file`, all through `_views.Integration.page`).

Always: every spelling of one file (`./a.pt`, `a//a.pt`, an absolute path) loads one cached
template, and the names remembered for that are bounded. Unless turned off (`strict_names`, chameleon-rs
only, on by default): names, and `load:` paths in the templates, that end up outside the template
folder are "not found"."""

from __future__ import annotations

import asyncio
import gc
import importlib.util
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Optional

import pytest

pytest.importorskip('starlette')
pytest.importorskip('flask')

import chameleon_rs
import chameleon_rs._settings
import chameleon_rs._views
import chameleon_rs.fastapi
import chameleon_rs.flask
import chameleon_rs.loader
import chameleon_rs.partials
import chameleon_rs.starlette
import chameleon_rs.web

MODULES = [chameleon_rs.fastapi, chameleon_rs.flask]


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    templates = tmp_path / 'templates'
    (templates / 'sub').mkdir(parents=True)
    (templates / 'sub' / 'p.pt').write_text('<p>${x}</p>')
    (tmp_path / 'outside.pt').write_text('<p>outside</p>')
    try:
        yield templates
    finally:
        chameleon_rs._settings.clear()


def spellings(folder: Path) -> list[str]:
    names = []
    for i in range(200):
        names.append('./' * (i % 10) + 'sub/' + '/' * (i // 10) + 'p.pt')
    names.append(str(folder / 'sub' / 'p.pt'))
    names.append(f'{folder}/sub/./p.pt')
    return names


@pytest.mark.parametrize('module', MODULES, ids=lambda m: m.__name__)
def test_every_spelling_loads_one_template(folder: Path, module: Any) -> None:
    chameleon_rs.configure(template_folder=str(folder))
    names = spellings(folder)
    assert len(set(names)) == 202
    for name in names:
        assert module.render(name, x=1) == '<p>1</p>'
    settings = chameleon_rs._settings.views[module.__name__.rpartition('.')[2]]
    assert settings is not None
    loader = settings.loader
    assert len(loader.registry) == 1
    # And again from the memo, with no new entries.
    for name in names:
        assert module.render(name, x=2) == '<p>2</p>'
    assert len(loader.registry) == 1


def test_a_remembered_name_costs_no_stat(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chameleon_rs.configure(template_folder=str(folder))
    assert chameleon_rs.fastapi.render('./sub/p.pt', x=1) == '<p>1</p>'

    def no_stat(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError('stat on the hot path')

    monkeypatch.setattr(chameleon_rs._views.os, 'stat', no_stat)
    assert chameleon_rs.fastapi.render('./sub/p.pt', x=2) == '<p>2</p>'


def test_names_of_missing_files_are_not_remembered(folder: Path) -> None:
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    for i in range(3000):
        with pytest.raises(ValueError, match=f'Template not found: nope{i}.pt.'):
            chameleon_rs.fastapi.render(f'nope{i}.pt')
    assert len(settings.loader.__dict__.get('_rs_names', {})) == 0
    assert len(settings.loader.registry) == 0


def test_remembered_names_are_bounded(folder: Path) -> None:
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    for i in range(3000):
        assert chameleon_rs.flask.render('./' * (i % 3) + 'sub/' + '/' * i + 'p.pt', x=i) == f'<p>{i}</p>'
    assert 0 < len(settings.loader.__dict__['_rs_names']) <= chameleon_rs._views.NAMES_LIMIT
    assert len(settings.loader.registry) == 1


def test_missing_template_error_is_unchanged(folder: Path) -> None:
    chameleon_rs.configure(template_folder=str(folder))
    with pytest.raises(ValueError, match=r'^Template not found: nope\.pt\.$') as info:
        chameleon_rs.fastapi.render('nope.pt')
    assert type(info.value) is ValueError
    # A directory is passed on to the loader, which loads it; rendering it fails.
    with pytest.raises(OSError, match='sub'):
        chameleon_rs.fastapi.render('sub')


def test_off_keeps_the_original_lookup(folder: Path) -> None:
    settings = chameleon_rs.configure(template_folder=str(folder), strict_names=False)
    assert settings is not None
    assert settings.strict_names is False
    assert chameleon_rs.fastapi.render('../outside.pt') == '<p>outside</p>'
    assert chameleon_rs.flask.render(str(folder.parent / 'outside.pt')) == '<p>outside</p>'
    assert chameleon_rs.flask.render('sub/../../outside.pt') == '<p>outside</p>'
    # Three spellings of the outside file, one template.
    assert len(settings.loader.registry) == 1


OUTSIDE = [
    '../outside.pt',
    'sub/../../outside.pt',
    '/etc/hosts',
    'chameleon_rs:templates/p.pt',
    '../templates-old/p.pt',
    '../outside.pt\0',
    ' ../outside.pt ',
    '../no-such-file.pt',
]
MISSING = ['sub/no.pt', 'sub/p.pt\0', '', ' ', '../templates/no.pt']


@pytest.fixture
def beside(folder: Path) -> Path:
    """A folder whose name starts with the template folder's."""
    old = folder.parent / 'templates-old'
    old.mkdir()
    (old / 'p.pt').write_text('<p>old</p>')
    return old


@pytest.mark.usefixtures('beside')
@pytest.mark.parametrize('module', MODULES, ids=lambda m: m.__name__)
@pytest.mark.parametrize('name', [*OUTSIDE, *MISSING])
def test_names_outside_the_folder_are_not_found(folder: Path, module: Any, name: str) -> None:
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    assert settings.strict_names is True
    with pytest.raises(ValueError, match='^Template not found: ') as info:
        module.render(name)
    # The loader's own error for a missing template, so `except ValueError` keeps working.
    assert type(info.value) is ValueError
    assert chameleon_rs._views.is_not_found(info.value)
    # The reason, whether or not there is such a file.
    assert ('strict_names' in str(info.value)) == (name in OUTSIDE)
    assert len(settings.loader.registry) == 0


@pytest.mark.parametrize('module', MODULES, ids=lambda m: m.__name__)
def test_any_path_to_a_file_in_the_folder_loads(folder: Path, module: Any) -> None:
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    names = ['sub/p.pt', './sub//p.pt', ' sub/p.pt ', 'sub/../sub/p.pt', '../templates/sub/p.pt']
    for name in [*names, str(folder / 'sub' / 'p.pt'), f'{folder}/../templates/sub/p.pt']:
        assert module.render(name, x=1) == '<p>1</p>'
    assert len(settings.loader.registry) == 1


def test_a_folder_with_two_paths(folder: Path) -> None:
    # As `/var` and `/private/var` on macOS, or a `current` link to a release.
    link = folder.parent / 'current'
    link.symlink_to(folder, target_is_directory=True)
    for configured, other in ((folder, link), (link, folder)):
        chameleon_rs.configure(template_folder=str(configured))
        assert chameleon_rs.fastapi.render(str(other / 'sub' / 'p.pt'), x=1) == '<p>1</p>'
        assert chameleon_rs.fastapi.render('sub/p.pt', x=2) == '<p>2</p>'


def test_a_symlink_in_the_folder_is_followed_but_not_back_out(folder: Path) -> None:
    elsewhere = folder.parent / 'elsewhere' / 'theme'
    elsewhere.mkdir(parents=True)
    (elsewhere / 't.pt').write_text('<p>theme</p>')
    (elsewhere.parent / 'secret.pt').write_text('<p>secret</p>')
    (folder / 'theme').symlink_to(elsewhere, target_is_directory=True)
    (folder / 'l.pt').write_text('<b metal:use-macro="load: ${n}"/>')
    chameleon_rs.configure(template_folder=str(folder))
    for render in (chameleon_rs.fastapi.render, lambda n: chameleon_rs.fastapi.render('l.pt', n=n)):
        assert render('theme/t.pt') == '<p>theme</p>'
        # `..` after the link is the template folder's, not the target's parent.
        with pytest.raises(ValueError, match='^Template not found: '):
            render('theme/../secret.pt')


# --- `load:` in templates and partials --------------------------------------------------------


def site(folder: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


LAYOUT = '<html metal:define-macro="m"><b metal:define-slot="s"/></html>'


@pytest.mark.usefixtures('beside')
@pytest.mark.parametrize('how', ['page', 'literal', 'partial', 'layout', 'macro', 'async'])
@pytest.mark.parametrize('name', OUTSIDE)
def test_load_finds_nothing_outside_the_folder(folder: Path, how: str, name: str) -> None:
    if how == 'literal' and '\0' in name:
        pytest.skip('not in a template file')
    # The paths of `OUTSIDE` are from the template folder: from `sub`, one more level up.
    spec = name.strip()
    spec = f'../{spec}' if not os.path.isabs(spec) and ':' not in spec else spec
    site(
        folder,
        {
            'sub/page.pt': '<b metal:use-macro="load: ${n}"/>',
            'sub/literal.pt': f'<b metal:use-macro="load: {spec}"/>' if how == 'literal' else '',
            'sub/partial.pt': "<i>${render_partial('sub/page.pt', n=n)}</i>",
            'sub/layout.pt': '<b metal:use-macro="load: ../sub/page.pt"/>',
            'sub/macro.pt': '<b tal:define="t load: page.pt" metal:use-macro="t"/>',
        },
    )
    chameleon_rs.configure(template_folder=str(folder))
    with pytest.raises(ValueError, match=r'Template not found: .*strict_names'):
        if how == 'async':
            asyncio.run(chameleon_rs.fastapi.render_async('sub/page.pt', n=spec))
        else:
            chameleon_rs.fastapi.render(f'sub/{how}.pt', n=spec)


def test_load_works_anywhere_in_the_folder(folder: Path) -> None:
    site(
        folder,
        {
            'shared/_layout.pt': '<html metal:use-macro="load: ../base/base.pt"><b fill-slot="s">'
            '<i metal:define-slot="s"/></b></html>'.replace('fill-slot', 'metal:fill-slot'),
            'base/base.pt': LAYOUT,
            'a/b/page.pt': '<html metal:use-macro="load: ../../shared/_layout.pt"><i metal:fill-slot="s">${v}</i></html>',
            'a/b/other.pt': '<html metal:use-macro="load: ${n}"><i metal:fill-slot="s">${v}</i></html>',
            'part.pt': "<div>${render_partial('a/b/page.pt', v=v)}</div>",
        },
    )
    chameleon_rs.configure(template_folder=str(folder))
    want = '<html><b><i>1</i></b></html>'
    chameleon_rs.fastapi.render('a/b/page.pt', v=1)
    assert ''.join(chameleon_rs.fastapi.render('a/b/page.pt', v=1).split()) == want
    assert ''.join(chameleon_rs.fastapi.render('part.pt', v=1).split()) == f'<div>{want}</div>'
    # From the page's own folder, then from the template folder, and as an absolute path.
    for name in ('../../shared/_layout.pt', 'shared/_layout.pt', str(folder / 'shared' / '_layout.pt')):
        assert ''.join(chameleon_rs.fastapi.render('a/b/other.pt', v=1, n=name).split()) == want


def test_each_alternative_of_a_load_is_checked(folder: Path) -> None:
    site(
        folder,
        {
            'p.pt': '<b metal:use-macro="load: ../outside.pt | sub/ok.pt"/>',
            'q.pt': '<b metal:use-macro="load: no.pt | ../outside.pt"/>',
            'sub/ok.pt': '<p>ok</p>',
        },
    )
    chameleon_rs.configure(template_folder=str(folder), strict_names=False)
    assert chameleon_rs.fastapi.render('p.pt') == '<p>outside</p>'
    assert chameleon_rs.fastapi.render('q.pt') == '<p>outside</p>'
    chameleon_rs.configure(strict_names=True)
    assert chameleon_rs.fastapi.render('p.pt') == '<p>ok</p>'
    with pytest.raises(ValueError, match='Template not found: ../outside.pt'):
        chameleon_rs.fastapi.render('q.pt')


def test_a_folder_beside_or_inside_another_configured_one(folder: Path) -> None:
    # The original libraries' setup: views and partials each have a folder, and a partial may use
    # a macro of the views' folder.
    site(
        folder,
        {
            'macros.pt': '<u>macros</u>',
            'partials/x.pt': '<i metal:use-macro="load: ../macros.pt"/>',
            'page.pt': "<p>${render_partial('x.pt')}</p>",
            'bad.pt': "<p>${render_partial('y.pt')}</p>",
            'partials/y.pt': '<i metal:use-macro="load: ../../outside.pt"/>',
        },
    )
    chameleon_rs.partials.register_extensions(str(folder / 'partials'))
    chameleon_rs.fastapi.global_init(str(folder))
    assert chameleon_rs.fastapi.render('page.pt') == '<p><u>macros</u></p>'
    with pytest.raises(ValueError, match='Template not found: ../../outside.pt'):
        chameleon_rs.fastapi.render('bad.pt')


def test_templates_loaded_directly_are_as_in_chameleon(folder: Path) -> None:
    # `PageTemplateFile` and `PageTemplateLoader` have no template folder: any path loads.
    site(folder, {'p.pt': '<b metal:use-macro="load: ../outside.pt"/>'})
    chameleon_rs.configure(template_folder=str(folder))
    assert chameleon_rs.PageTemplateFile(str(folder / 'p.pt'))() == '<p>outside</p>'
    assert chameleon_rs.PageTemplateLoader(str(folder))['p.pt']() == '<p>outside</p>'
    assert chameleon_rs.PageTemplateLoader(str(folder))['../outside.pt']() == '<p>outside</p>'
    with pytest.raises(ValueError, match='Template not found'):
        chameleon_rs.fastapi.render('p.pt')


def jinja_style() -> dict[str, Any]:
    made: dict[str, Any] = {'starlette': chameleon_rs.starlette.Templates}
    if importlib.util.find_spec('litestar'):
        from chameleon_rs.litestar import ChameleonEngine

        made['litestar'] = ChameleonEngine
    if importlib.util.find_spec('robyn'):
        from chameleon_rs.robyn import ChameleonTemplate

        made['robyn'] = ChameleonTemplate
    return made


@pytest.mark.parametrize('make', jinja_style().values(), ids=jinja_style())
def test_the_jinja_style_classes_check_load(folder: Path, make: Any) -> None:
    site(
        folder,
        {
            'p.pt': '<b metal:use-macro="load: ../outside.pt"/>',
            'sub/q.pt': '<b metal:use-macro="load: ../ok.pt"/>',
            'ok.pt': '<p>ok</p>',
        },
    )
    strict, loose = make(str(folder)), make(str(folder), strict_names=False)
    with pytest.raises(ValueError, match='Template not found: ../outside.pt'):
        strict.loader['p.pt']()
    assert strict.loader['sub/q.pt']() == loose.loader['sub/q.pt']() == '<p>ok</p>'
    assert loose.loader['p.pt']() == '<p>outside</p>'


def test_the_jinja_style_classes_folders(folder: Path) -> None:
    # Several folders: all are inside. The configured one: its settings.
    theme = folder.parent / 'theme'
    site(theme, {'base.pt': '<p>base</p>'})
    site(
        folder,
        {'p.pt': '<b metal:use-macro="load: ../theme/base.pt"/>', 'q.pt': '<b metal:use-macro="load: ../outside.pt"/>'},
    )
    chameleon_rs.configure(template_folder=str(folder))
    one = chameleon_rs.starlette.Templates()
    for name in ('p.pt', 'q.pt'):
        with pytest.raises(ValueError, match='Template not found: '):
            one.get_template(name)()
    both = chameleon_rs.starlette.Templates([folder, theme])
    assert both.get_template('p.pt')() == '<p>base</p>'
    with pytest.raises(ValueError, match='Template not found: '):
        both.get_template('q.pt')()
    chameleon_rs.configure(strict_names=False)
    assert one.get_template('q.pt')() == '<p>outside</p>'
    # A package's folder has no path to stay in.
    packaged = chameleon_rs.starlette.Templates('chameleon_rs:templates')
    assert '_rs_inside' not in packaged.loader.kwargs
    with pytest.raises(TypeError, match='loader options'):
        chameleon_rs.starlette.Templates(strict_names=False)


@pytest.mark.parametrize('make', jinja_style().values(), ids=jinja_style())
def test_the_jinja_style_classes_take_any_kind_of_path(folder: Path, make: Any) -> None:
    site(folder, {'p.pt': '<b metal:use-macro="load: sub/q.pt"/>', 'sub/q.pt': '<p>q</p>'})
    for directory in (folder, str(folder), [folder], [str(folder)]):
        assert make(directory).loader['p.pt']() == '<p>q</p>'


@pytest.mark.parametrize('make', jinja_style().values(), ids=jinja_style())
def test_a_relative_folder_is_where_the_process_is(
    folder: Path, make: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    site(folder, {'sub/a.pt': '<b metal:use-macro="load: ${n}"/>', 'b.pt': '<p>b</p>', 'c.pt': '<p>c</p>'})
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    # Named before the process changes to its directory, as at import time.
    monkeypatch.chdir(elsewhere)
    engine = make('templates')
    monkeypatch.chdir(tmp_path)
    page = engine.loader['sub/a.pt']
    assert page(n='../b.pt') == '<p>b</p>'
    # A template already loaded knows its folder.
    monkeypatch.chdir(elsewhere)
    assert page(n='../c.pt') == '<p>c</p>'
    with pytest.raises(ValueError, match='Template not found: ../../outside.pt'):
        page(n='../../outside.pt')


def test_a_relative_folder_of_a_flask_app(folder: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import flask

    site(folder, {'a.pt': '<b metal:use-macro="load: sub/b.pt"/>', 'sub/b.pt': '<p>b</p>'})
    monkeypatch.chdir(tmp_path)
    app = flask.Flask('x')
    chameleon_rs.flask.configure('templates', app=app)
    other = tmp_path / 'other'
    site(other / 'templates', {'a.pt': '<b metal:use-macro="load: sub/b.pt"/>', 'sub/b.pt': '<p>other</p>'})
    monkeypatch.chdir(other)
    with app.test_request_context():
        assert chameleon_rs.flask.render('a.pt') == '<p>other</p>'


@pytest.mark.parametrize('how', ['Templates', 'flask'])
def test_partials_registered_in_a_folder_of_an_apps_own(folder: Path, how: str) -> None:
    # Only the partials have a process-wide folder; the pages' folder, which holds it, is an app's.
    import flask

    site(
        folder,
        {
            'p.pt': "<p>${render_partial('x.pt', n=n)}</p>",
            'partials/x.pt': '<b metal:use-macro="load: ${n}"/>',
            'shared/l.pt': '<i>l</i>',
        },
    )
    beside = folder.parent / 'beside'
    site(beside, {'q.pt': '<p>beside</p>'})
    chameleon_rs.partials.register_extensions(str(folder / 'partials'))
    templates, other = chameleon_rs.starlette.Templates(folder), chameleon_rs.starlette.Templates(beside)
    app = flask.Flask('x')

    def render(n: str) -> str:
        if how == 'Templates':
            return str(templates.get_template('p.pt')(n=n))
        with app.test_request_context():
            return chameleon_rs.flask.render('p.pt', n=n)

    if how == 'flask':
        chameleon_rs.flask.configure(str(folder), app=app)
    assert render('../shared/l.pt') == '<p><i>l</i></p>'
    # Another app's folder is not this one's.
    assert other.get_template('q.pt')() == '<p>beside</p>'
    for name in ('../../outside.pt', '../../beside/q.pt'):
        with pytest.raises(ValueError, match='Template not found: .*strict_names'):
            render(name)


def test_partials_registered_in_one_of_several_folders(folder: Path) -> None:
    base = folder.parent / 'base'
    site(base, {'l.pt': '<i>l</i>'})
    site(folder, {'p.pt': "${render_partial('x.pt')}", 'partials/x.pt': '<b metal:use-macro="load: ../../base/l.pt"/>'})
    chameleon_rs.partials.register_extensions(str(folder / 'partials'))
    # The folders count whether or not the `Templates` is still there.
    page = chameleon_rs.starlette.Templates([base, folder]).get_template('p.pt')
    gc.collect()
    assert page() == '<i>l</i>'


def test_a_name_in_another_folder(folder: Path) -> None:
    # A view's name may be in the configured folders, not in one that only holds them.
    site(folder, {'admin.pt': '<p>admin</p>', 'public/p.pt': '<p/>', 'partials/row.pt': '<p>row</p>'})
    chameleon_rs.partials.register_extensions(str(folder / 'partials'))
    chameleon_rs.fastapi.global_init(str(folder / 'public'))
    templates = chameleon_rs.starlette.Templates(folder)
    assert chameleon_rs.fastapi.render('../partials/row.pt') == '<p>row</p>'
    with pytest.raises(ValueError, match='strict_names'):
        chameleon_rs.fastapi.render('../admin.pt')
    assert templates.get_template('admin.pt')() == '<p>admin</p>'


def test_a_name_through_a_symlink_is_not_remembered_for_another_file(folder: Path) -> None:
    site(folder, {'v2/pages/p.pt': '<p/>', 'v2/_l.pt': '<p>v2</p>', '_l.pt': '<p>root</p>'})
    (folder / 'cur').symlink_to('v2/pages', target_is_directory=True)
    chameleon_rs.configure(template_folder=str(folder))
    for _ in range(2):
        assert chameleon_rs.fastapi.render('cur/../_l.pt') == '<p>root</p>'
        assert chameleon_rs.fastapi.render('v2/_l.pt') == '<p>v2</p>'
        assert chameleon_rs.fastapi.render('_l.pt') == '<p>root</p>'


def test_a_name_no_file_can_have(folder: Path) -> None:
    site(folder, {'l.pt': '<b metal:use-macro="load: ${n}"/>'})
    chameleon_rs.configure(template_folder=str(folder))
    for name in ('../\ud800.pt', '\ud800.pt', 'x' * 300 + '/../../z.pt'):
        for args in ((name, {}), ('l.pt', {'n': name})):
            with pytest.raises(ValueError, match='^Template not found: '):
                chameleon_rs.fastapi.render(args[0], **args[1])


def test_a_partial_above_the_folder_loads_the_files_beside_it(tmp_path: Path) -> None:
    # `render_partial` looks in the whole `templates` folder of a package (partials.qmd).
    site(
        tmp_path / 'pkg',
        {
            '__init__.py': '',
            'templates/site/p.pt': "<p>${render_partial('shared/c.pt', n=n)}</p>",
            'templates/shared/c.pt': '<b metal:use-macro="load: ${n}"/>',
            'templates/shared/d.pt': '<i>d</i>',
            'secret.pt': '<i>secret</i>',
        },
    )
    templates = chameleon_rs.starlette.Templates(tmp_path / 'pkg' / 'templates' / 'site')
    assert templates.get_template('p.pt')(n='d.pt') == '<p><i>d</i></p>'
    with pytest.raises(ValueError, match='Template not found: ../../secret.pt'):
        templates.get_template('p.pt')(n='../../secret.pt')


def test_a_folder_added_to_the_search_path(folder: Path) -> None:
    more = folder.parent / 'more'
    site(more, {'q.pt': '<b metal:use-macro="load: r.pt"/>', 'r.pt': '<i>r</i>'})
    templates = chameleon_rs.starlette.Templates([str(folder)])
    templates.loader.search_path.append(str(more))  # ty: ignore[unresolved-attribute]
    assert templates.get_template('q.pt')() == '<i>r</i>'


@pytest.mark.parametrize('strict', [True, False])
def test_a_partial_of_a_page_with_builtins_of_its_own(folder: Path, strict: bool) -> None:
    # It gets the page's names, but the registered folder's `strict_names`: this page has none.
    site(folder, {'q.pt': "<p>${render_partial('p.pt', n=n)}</p>", 'p.pt': '<b metal:use-macro="load: ${n}"/>'})
    chameleon_rs.configure(template_folder=str(folder), strict_names=strict)
    page = chameleon_rs.PageTemplateLoader(str(folder), extra_builtins={'k': 2})['q.pt']
    if strict:
        with pytest.raises(ValueError, match=r'Template not found: \.\./outside.pt'):
            page(n='../outside.pt')
    else:
        assert page(n='../outside.pt') == '<p><p>outside</p></p>'


def test_spellings_in_load_do_not_grow_the_cache(folder: Path) -> None:
    site(folder, {'a.pt': '<b metal:use-macro="load: ${n}"/>', 'ok.pt': '<i>ok</i>'})
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    page = settings.loader['a.pt']
    loader = page._loader.func.__self__  # ty: ignore[unresolved-attribute]
    names = [f'{piece * i}ok.pt' for i in range(50) for piece in ('./', 'sub/../', '../templates/')]
    if (folder / 'OK.pt').exists():
        # A filesystem that ignores case.
        names += ['OK.pt', 'Ok.pt', 'oK.pt', 'ok.PT', '../TEMPLATES/ok.pt']
    for name in names:
        assert page(n=name) == '<i>ok</i>'
    assert len({id(template) for template in loader.registry.values()}) == 1
    # The path from the page's folder, and those with `../templates` before it.
    assert len(loader.registry) <= 2
    assert len(loader.__dict__['_rs_files']) == 1


@pytest.mark.parametrize('spelling', ['n.pt', ' n.pt', '\n  n.pt ', './n.pt', ' sub/../n.pt'])
def test_a_loaded_template_is_found_again_at_once(folder: Path, spelling: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # Any spelling, and above all the usual one, with a space after `load:`, which no longer costs a
    # full lookup for the space.
    site(folder, {'a.pt': f'<b metal:use-macro="load:{spelling}"/>', 'n.pt': '<i>${x}</i>'})
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    page = settings.loader['a.pt']
    assert page(x=1) == '<i>1</i>'
    slow: list[str] = []
    looked_up = chameleon_rs.loader.load_inside

    def lookup(*args: Any, **kwargs: Any) -> Any:
        slow.append(args[2])
        return looked_up(*args, **kwargs)

    def not_again(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError('looked for the file again')

    monkeypatch.setattr(chameleon_rs.loader, 'load_inside', lookup)
    monkeypatch.setattr(chameleon_rs.loader, 'find_inside', not_again)
    assert page(x=2) == '<i>2</i>'
    assert len(slow) == (0 if spelling.strip() == 'n.pt' else 1)
    assert list(page._loader.func.__self__.registry) == [('n.pt',)]  # ty: ignore[unresolved-attribute]


def test_a_very_long_name_is_refused_at_once(folder: Path) -> None:
    # Names can come from a request's body.
    site(folder, {'l.pt': '<b metal:use-macro="load: ${n}"/>', 'r.pt': '${render_partial(n)}'})
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    templates = chameleon_rs.starlette.Templates(folder)
    start = time.perf_counter()
    for name in ('/a' * 500_000, '../' * 300_000 + 'x.pt', './' * 500_000 + 'sub/p.pt', 'é' * 1_000_000):
        for render in (
            lambda n: chameleon_rs.fastapi.render('l.pt', n=n),
            lambda n: chameleon_rs.fastapi.render('r.pt', n=n),
            chameleon_rs.fastapi.render,
            templates.get_template,
        ):
            with pytest.raises(ValueError, match='^Template not found: ') as info:
                render(name)
            if render != templates.get_template:
                assert len(str(info.value).splitlines()[0]) < 400
    # 16 of them. The time is mostly for the error's message, which has the variables.
    assert time.perf_counter() - start < 2
    assert name not in settings.loader.__dict__.get('_rs_names', {})
    # The longest that are looked for.
    start = time.perf_counter()
    for _ in range(10):
        with pytest.raises(ValueError, match='strict_names'):
            chameleon_rs.fastapi.render('/a' * 2048)
    assert time.perf_counter() - start < 2


def test_dot_dots_past_the_root_do_not_grow_the_cache(folder: Path) -> None:
    site(folder, {'a/l.pt': '<b metal:use-macro="load: ${n}"/>', 'ok.pt': '<i>ok</i>'})
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    page = settings.loader['a/l.pt']
    loader = page._loader.func.__self__  # ty: ignore[unresolved-attribute]
    drive, rest = os.path.splitdrive(str(folder / 'ok.pt'))
    for i in range(600):
        assert page(n='../' * (len(folder.parts) + i) + rest[1:]) == '<i>ok</i>', drive
    assert len(loader.registry) <= 2
    assert len(loader.__dict__['_rs_files']) == 1


def test_paths_through_links_do_not_grow_the_cache(folder: Path) -> None:
    # As `/proc/self/root` is on Linux, a link outside the folder to one above it.
    links = [folder.parent / 'r1', folder.parent / 'r2']
    try:
        for link in links:
            link.symlink_to(folder.parent, target_is_directory=True)
    except OSError:
        pytest.skip('no symlinks here')
    site(folder, {'a.pt': '<b metal:use-macro="load: ${n}"/>', 'sub/ok.pt': '<i metal:use-macro="load: in.pt"/>'})
    site(folder, {'sub/in.pt': '<i>in</i>'})
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    page = settings.loader['a.pt']
    loader = page._loader.func.__self__  # ty: ignore[unresolved-attribute]
    for i in range(1000):
        path = '/'.join('r1' if i >> bit & 1 else 'r2' for bit in range(10))
        assert page(n=f'{folder.parent}/{path}/{folder.name}/sub/ok.pt') == '<i>in</i>'
    assert len(loader.__dict__['_rs_files']) == 1
    assert not loader.registry


def test_a_link_in_the_folder_keeps_its_own_path(folder: Path) -> None:
    # What a template loads is beside the link, not beside the file it leads to.
    site(folder, {'a.pt': '<b metal:use-macro="load: ${n}"/>', 'sub/in.pt': '<i>sub</i>', 'in.pt': '<i>top</i>'})
    site(folder, {'page.pt': '<i metal:use-macro="load: in.pt"/>'})
    try:
        (folder / 'sub' / 'page.pt').symlink_to(folder / 'page.pt')
        (folder / 'up').symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip('no symlinks here')
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    page = settings.loader['a.pt']
    assert page(n='page.pt') == '<i>top</i>'
    assert page(n='sub/page.pt') == '<i>sub</i>'
    # Also by another name of the folder.
    (folder.parent / 'alias').symlink_to(folder, target_is_directory=True)
    names = ['alias', 'TEMPLATES'] if (folder.parent / 'TEMPLATES').exists() else ['alias']
    for name in names:
        assert page(n=str(folder.parent / name / 'sub' / 'page.pt')) == '<i>sub</i>'
    # By a link to the file itself, it is the file it leads to.
    (folder.parent / 'link.pt').symlink_to(folder / 'sub' / 'in.pt')
    assert page(n=str(folder.parent / 'link.pt')) == '<i>sub</i>'


def test_a_path_that_leaves_the_folder_while_it_is_looked_up(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site(folder, {'a.pt': '<b metal:use-macro="load: ${n}"/>', 'ok.pt': '<i>ok</i>'})
    site(folder.parent / 'secret', {'ok.pt': '<i>secret</i>'})
    flip = folder.parent / 'flip'
    try:
        flip.symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip('no symlinks here')
    in_any = chameleon_rs._files.in_any

    def in_any_then_flip(path: str, folders: list[str]) -> bool:
        found = in_any(path, folders)
        flip.unlink()
        flip.symlink_to(folder.parent / 'secret', target_is_directory=True)
        return found

    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    page = settings.loader['a.pt']
    monkeypatch.setattr(chameleon_rs._files, 'in_any', in_any_then_flip)
    with pytest.raises(ValueError, match='^Template not found: '):
        page(n=str(flip / 'ok.pt'))


def test_a_loader_starts_over_when_it_is_full(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chameleon_rs.loader, 'FILES_LIMIT', 5)
    site(folder, {'a.pt': '<b metal:use-macro="load: ${n}"/>', **{f'{i}.pt': f'<i>{i}</i>' for i in range(20)}})
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    page = settings.loader['a.pt']
    loader = page._loader.func.__self__  # ty: ignore[unresolved-attribute]
    for i in [*range(20), *range(20)]:
        assert page(n=f'{i}.pt') == f'<i>{i}</i>'
        assert len(loader.registry) <= 5
        assert len(loader.__dict__['_rs_files']) <= 5


def test_files_whose_names_differ_only_in_case(folder: Path) -> None:
    site(folder, {'a.pt': '<b metal:use-macro="load: ${n}"/>', 'one.pt': '<i>one</i>', 'ONE.pt': '<i>ONE</i>'})
    if (folder / 'one.pt').read_text() == '<i>ONE</i>':
        pytest.skip('a filesystem that ignores case')
    chameleon_rs.configure(template_folder=str(folder))
    for _ in range(2):
        assert chameleon_rs.fastapi.render('a.pt', n='one.pt') == '<i>one</i>'
        assert chameleon_rs.fastapi.render('a.pt', n='ONE.pt') == '<i>ONE</i>'


def test_the_folder_in_another_case(folder: Path) -> None:
    other = folder.parent / 'TEMPLATES'
    site(folder, {'a.pt': '<b metal:use-macro="load: ${n}"/>', 'l.pt': '<i>l</i>'})
    chameleon_rs.configure(template_folder=str(folder))
    if other.exists():
        assert chameleon_rs.fastapi.render('a.pt', n=str(other / 'l.pt')) == '<i>l</i>'
        assert chameleon_rs.fastapi.render('a.pt', n='../Templates/l.pt') == '<i>l</i>'
    else:
        # Another folder, with a name that differs only in case.
        site(other, {'l.pt': '<i>other</i>'})
        with pytest.raises(ValueError, match='strict_names'):
            chameleon_rs.fastapi.render('a.pt', n=str(other / 'l.pt'))


def test_strict_names_covers_response_and_error_pages(folder: Path) -> None:
    chameleon_rs.configure(template_folder=str(folder), strict_names=True)
    with pytest.raises(ValueError, match='^Template not found: '):
        chameleon_rs.fastapi.response('../outside.pt')

    @chameleon_rs.fastapi.template('../outside.pt')
    def view() -> dict[str, Any]:
        return {}

    with pytest.raises(ValueError, match='^Template not found: '):
        view()

    @chameleon_rs.fastapi.template('sub/p.pt')
    def errors() -> dict[str, Any]:
        raise chameleon_rs.web.ErrorPage('../outside.pt', 500)

    with pytest.raises(ValueError, match='^Template not found: '):
        errors()


def test_strict_names_compiles_as_before(folder: Path) -> None:
    # The same program and digest, on or off.
    digests = set()
    for strict in (True, False):
        settings = chameleon_rs.configure(template_folder=str(folder), strict_names=strict)
        assert settings is not None
        page = settings.loader['sub/p.pt']
        assert page(x=1) == '<p>1</p>'
        digests.add(page.digest(page.read(), ('x',)))
    assert len(digests) == 1


def test_configure_round_trip(folder: Path) -> None:
    settings = chameleon_rs.configure(template_folder=str(folder))
    assert settings is not None
    assert settings.strict_names is True
    assert 'strict_names' not in repr(settings)
    loose = chameleon_rs.configure(strict_names=False)
    assert loose is not None
    assert loose.strict_names is False
    assert repr(loose).endswith(', strict_names=False)')
    # Left out, it keeps its value, and a framework's own configure() starts from it.
    kept = chameleon_rs.configure(auto_reload=True)
    assert kept is not None
    assert kept.strict_names is False
    chameleon_rs.fastapi.configure(template_folder=str(folder))
    integration = chameleon_rs._settings.views['fastapi']
    assert integration is not None
    assert integration.strict_names is False
    assert chameleon_rs.fastapi.render('../outside.pt') == '<p>outside</p>'
    both = chameleon_rs.configure(strict_tags=True)
    assert repr(both).endswith(', strict_tags=True, strict_names=False)')
    on = chameleon_rs.configure(strict_names=True, strict_tags=False)
    assert on is not None
    assert on.strict_names is True
    with pytest.raises(ValueError, match='^Template not found: '):
        chameleon_rs.fastapi.render('../outside.pt')


@pytest.mark.parametrize(
    ('value', 'expected'),
    [('1', True), ('yes', True), ('0', False), (' No ', False), (None, True), ('', True), ('disabled?', True)],
)
def test_environment_variable_sets_the_default(folder: Path, value: Optional[str], expected: bool) -> None:
    code = (
        'import chameleon_rs, chameleon_rs.fastapi, sys\n'
        f'settings = chameleon_rs.configure(template_folder={str(folder)!r})\n'
        'print(settings.strict_names)\n'
        'try:\n'
        "    chameleon_rs.fastapi.render('../outside.pt')\n"
        "    print('loaded')\n"
        'except ValueError as e:\n'
        "    print(str(e).partition('. ')[0])\n"
        # A configure() argument wins over the variable.
        'print(chameleon_rs.configure(strict_names=False).strict_names)\n'
    )
    env = {k: v for k, v in os.environ.items() if k != 'CHAMELEON_STRICT_NAMES'}
    if value is not None:
        env['CHAMELEON_STRICT_NAMES'] = value
    out = subprocess.run([sys.executable, '-P', '-c', code], env=env, capture_output=True, text=True, check=True)
    lines = out.stdout.splitlines()
    assert lines[0] == str(expected)
    assert lines[1] == ('Template not found: ../outside.pt' if expected else 'loaded')
    assert lines[2] == 'False'
    # Not reported as an unknown variable (`make test` sets other `CHAMELEON_*` ones).
    assert 'unknown environment variable set: "CHAMELEON_STRICT_NAMES' not in out.stderr
    # A value that isn't understood leaves it on, and says so.
    assert ('CHAMELEON_STRICT_NAMES must be 1 or 0' in out.stderr) == (value in {'', 'disabled?'})


@pytest.mark.parametrize('module', MODULES)
def test_directory_spellings_do_not_grow_the_cache(folder: Path, module: Any) -> None:
    # The loader takes a directory for a template (reading it fails, as in Chameleon). An entry for
    # each spelling of it would let a name built from request data (`f'sub/{slug}'`) grow the cache
    # without bound.
    chameleon_rs.configure(template_folder=str(folder), strict_names=True)
    settings = chameleon_rs._settings.views[module.__name__.rsplit('.', 1)[1]]
    assert settings is not None
    loader = settings.loader
    for i in range(50):
        with pytest.raises(IsADirectoryError):
            module.render('sub/' + './' * (i % 7) + '/' * (i // 7))
    # Nor the spellings a case-insensitive filesystem adds (elsewhere `SUB` is not found).
    for name in ('sub', 'SUB', 'Sub', 'sUb'):
        with pytest.raises((IsADirectoryError, ValueError)):
            module.render(name)
    assert len(loader.registry) == 0


@pytest.mark.parametrize('module', MODULES)
def test_absolute_directory_spellings_do_not_grow_the_cache(folder: Path, module: Any) -> None:
    # The default settings take an absolute path as it is.
    chameleon_rs.configure(template_folder=str(folder))
    settings = chameleon_rs._settings.views[module.__name__.rsplit('.', 1)[1]]
    assert settings is not None
    for i in range(1, 20):
        with pytest.raises(IsADirectoryError):
            module.render(str(folder / 'sub') + '/.' * i)
    assert len(settings.loader.registry) == 0


def test_the_legacy_setup_call_keeps_strict_names(folder: Path) -> None:
    # `global_init(..., cache_init=False)` replaces the settings and has no argument for the opt-in
    # checks, so it must carry them over.
    chameleon_rs.configure(template_folder=str(folder), strict_names=True)
    chameleon_rs.fastapi.global_init(str(folder), cache_init=False)
    with pytest.raises(ValueError, match='Template not found'):
        chameleon_rs.fastapi.render('../outside.pt')


def test_a_model_key_named_offload_is_a_template_variable(folder: Path) -> None:
    # `PageTemplate.render_async` has an `offload` argument of its own. A model passed on as its
    # keywords would move the render to a thread, await nothing and hide the variable.
    import asyncio

    (folder / 'o.pt').write_text('<p>${value} ${offload}</p>')
    chameleon_rs.fastapi.global_init(str(folder), cache_init=False)

    async def value() -> int:
        return 1

    async def main() -> str:
        return await chameleon_rs.fastapi.render_async('o.pt', value=value(), offload='dock 7')

    assert asyncio.run(main()) == '<p>1 dock 7</p>'


def test_names_without_a_file_are_not_kept(folder: Path) -> None:
    # By default an absolute path or a package spec is taken as it is: a template kept for every
    # such name, missing or not, would grow the cache without bound.
    chameleon_rs.fastapi.global_init(str(folder), cache_init=False)
    settings = chameleon_rs._settings.views['fastapi']
    assert settings is not None
    for i in range(20):
        for name in (f'/nonexistent/{i}.pt', f'os:nothing{i}.pt', f'chameleon_rs:nothing{i}.pt', f'missing{i}.pt'):
            with pytest.raises(Exception):  # noqa: B017 - whatever reading it raises, as before
                chameleon_rs.fastapi.render(name)
    assert len(settings.loader.registry) == 0
    assert chameleon_rs.fastapi.render('sub/p.pt', x=1) == '<p>1</p>'
    assert len(settings.loader.registry) == 1
