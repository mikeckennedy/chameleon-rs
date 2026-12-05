"""`configure(builtins=...)` (chameleon-rs): names every template loaded by name can use, set once
at startup instead of passed in every view's model (Jinja's `env.globals`). Delivered to each
template as Chameleon's `extra_builtins`, through the configured loader."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import chameleon_rs
import chameleon_rs._settings as settings_module
import pytest
from chameleon_rs.partials import render_partial

flask = pytest.importorskip('flask')

import chameleon_rs.flask as chameleon_flask

TEMPLATES = {
    'page.pt': '<link href="/site.css?cache_id=${cache_id(\'/site.css\')}"/>${render_partial("shared/_p.pt")}',
    'shared/_p.pt': '<i>${cache_id("/p.js")}</i>',
    'model.pt': '<p>${cache_id}</p>',
}


def first(path: str) -> str:
    return f'1{path}'


def second(path: str) -> str:
    return f'2{path}'


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    for name, body in TEMPLATES.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    yield tmp_path
    settings_module.clear()


def flask_page(app: Any, template_file: str = 'page.pt', model: Any = None) -> str:
    @app.get('/')
    @chameleon_flask.template(template_file)
    def index() -> Any:
        return model or {}

    return app.test_client().get('/').get_data(as_text=True)  # type: ignore[no-any-return]


PAGE = '<link href="/site.css?cache_id=1/site.css"/><i>1/p.js</i>'


def test_flask_page_and_its_partial(folder: Path) -> None:
    chameleon_rs.configure(template_folder=folder, builtins={'cache_id': first})
    assert flask_page(flask.Flask('a')) == PAGE


def test_partials_rendered_directly(folder: Path) -> None:
    chameleon_rs.configure(template_folder=folder, builtins={'cache_id': first})
    assert render_partial('shared/_p.pt').html_text == '<i>1/p.js</i>'


def test_a_model_key_wins(folder: Path) -> None:
    chameleon_rs.configure(template_folder=folder, builtins={'cache_id': first})
    assert chameleon_flask.render('model.pt', cache_id='mine') == '<p>mine</p>'


def test_per_app_configure(folder: Path) -> None:
    chameleon_rs.configure(template_folder=folder, builtins={'cache_id': first})
    app = flask.Flask('a')
    chameleon_flask.configure(app=app, builtins={'cache_id': second})
    # The app's page and the partial it calls (the registered folder's, built with the app's
    # names), and the process-wide ones unchanged.
    assert flask_page(app) == '<link href="/site.css?cache_id=2/site.css"/><i>2/p.js</i>'
    assert flask_page(flask.Flask('b')) == PAGE
    assert render_partial('shared/_p.pt').html_text == '<i>1/p.js</i>'


def test_per_app_configure_with_its_own_folder(folder: Path) -> None:
    app = flask.Flask('a')
    chameleon_flask.configure(folder, app=app, builtins={'cache_id': second})
    assert flask_page(app) == '<link href="/site.css?cache_id=2/site.css"/><i>2/p.js</i>'


def test_other_integrations_take_builtins(folder: Path) -> None:
    pytest.importorskip('fastapi')
    import chameleon_rs.fastapi

    chameleon_rs.fastapi.configure(folder, builtins={'cache_id': first})
    assert chameleon_rs.fastapi.render('shared/_p.pt') == '<i>1/p.js</i>'


def test_a_repeated_configure_replaces_them_and_templates_follow(folder: Path) -> None:
    chameleon_rs.configure(template_folder=folder, builtins={'cache_id': first, 'other': 1})
    assert render_partial('shared/_p.pt').html_text == '<i>1/p.js</i>'
    # Left out: kept.
    settings = chameleon_rs.configure(auto_reload=True)
    assert settings is not None
    assert dict(settings.builtins) == {'cache_id': first, 'other': 1}
    # Given: replaces the old names whole, and templates already compiled pick it up.
    settings = chameleon_rs.configure(builtins={'cache_id': second})
    assert settings is not None
    assert dict(settings.builtins) == {'cache_id': second}
    assert render_partial('shared/_p.pt').html_text == '<i>2/p.js</i>'
    assert flask_page(flask.Flask('a')) == '<link href="/site.css?cache_id=2/site.css"/><i>2/p.js</i>'
    # `{}`: none.
    chameleon_rs.configure(builtins={})
    with pytest.raises(NameError):
        render_partial('shared/_p.pt')


def test_the_dict_is_copied(folder: Path) -> None:
    names = {'cache_id': first}
    chameleon_rs.configure(template_folder=folder, builtins=names)
    names['cache_id'] = second
    assert render_partial('shared/_p.pt').html_text == '<i>1/p.js</i>'


def test_global_init_keeps_them(folder: Path) -> None:
    chameleon_rs.configure(template_folder=folder, builtins={'cache_id': first})
    chameleon_flask.clear()
    chameleon_flask.global_init(str(folder))
    assert chameleon_flask.render('shared/_p.pt') == '<i>1/p.js</i>'


def test_render_partial_may_be_replaced(folder: Path) -> None:
    chameleon_rs.configure(template_folder=folder, builtins={'render_partial': lambda path: f'[{path}]'})
    assert (
        chameleon_flask.render('page.pt', cache_id=first)
        == '<link href="/site.css?cache_id=1/site.css"/>[shared/_p.pt]'
    )


def test_repr(folder: Path) -> None:
    settings = chameleon_rs.configure(template_folder=folder, builtins={'b': 1, 'a': 2})
    assert repr(settings).endswith(", restricted_namespace=True, builtins=['a', 'b'])")
    assert 'builtins' not in repr(chameleon_rs.configure(builtins={}))


@pytest.mark.parametrize(
    ('names', 'error', 'message'),
    [
        ({'cache id': first}, ValueError, "builtins: 'cache id' is not a valid Python identifier"),
        ({'': first}, ValueError, "builtins: '' is not a valid Python identifier"),
        ({'class': first}, ValueError, "builtins: 'class' is not a valid Python identifier"),
        ({1: first}, TypeError, 'builtins: names must be strings, not 1'),
        ({'template': first}, ValueError, "builtins: 'template' is reserved for the template engine"),
        ({'macros': first}, ValueError, "builtins: 'macros' is reserved for the template engine"),
        ({'nothing': first}, ValueError, "builtins: 'nothing' is reserved for the template engine"),
        ({'econtext': first}, ValueError, "builtins: 'econtext' is reserved for the template engine"),
        ({'__loader': first}, ValueError, "builtins: '__loader' is reserved for the template engine"),
        ([('cache_id', first)], TypeError, 'builtins must be a dict of names to values'),
    ],
)
def test_invalid_names_change_nothing(
    folder: Path, tmp_path_factory: pytest.TempPathFactory, names: Any, error: type[Exception], message: str
) -> None:
    before = chameleon_rs.configure(template_folder=folder, builtins={'cache_id': first})
    other = tmp_path_factory.mktemp('other')
    with pytest.raises(error) as info:
        chameleon_rs.configure(template_folder=other, builtins=names, partial_search='registered')
    assert str(info.value).startswith(message)
    assert settings_module.partials is before
    assert settings_module.search_mode == 'caller'
    app = flask.Flask('a')
    with pytest.raises(error):
        chameleon_flask.configure(app=app, builtins=names)
    assert 'chameleon_rs' not in app.extensions
