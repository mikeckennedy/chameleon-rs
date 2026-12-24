"""The exceptions the web framework integrations share (`chameleon_rs.web`)."""

import copy
import importlib
import pickle
from collections.abc import Callable
from typing import Any

import pytest
from chameleon_rs.web import ErrorPage, NotFound

DATA = {'items': [1, 2]}


class OwnPage(ErrorPage):
    """An application's own, with other parameters than the base class."""

    def __init__(self, user_id: int, *, reason: str) -> None:
        super().__init__('errors/user.pt', 403, f'{user_id}: {reason}', {'user_id': user_id})
        self.reason = reason


PAGES: dict[str, Callable[[], ErrorPage]] = {
    'message': lambda: ErrorPage('errors/500.pt', 500, 'boom'),
    'no message': lambda: ErrorPage('errors/500.pt', 500),
    'data': lambda: ErrorPage('errors/500.pt', 500, 'boom', DATA),
    'not found': lambda: NotFound('gone', 'errors/gone.pt', DATA),
    'own': lambda: OwnPage(7, reason='banned'),
}

COPIERS: dict[str, Callable[[Any], Any]] = {
    'copy': copy.copy,
    'deepcopy': copy.deepcopy,
    **{
        f'pickle {protocol}': lambda e, protocol=protocol: pickle.loads(pickle.dumps(e, protocol))
        for protocol in range(pickle.HIGHEST_PROTOCOL + 1)
    },
}


def assert_same(copied: ErrorPage, page: ErrorPage) -> None:
    assert copied is not page
    assert type(copied) is type(page)
    assert (vars(copied), copied.args, str(copied)) == (vars(page), page.args, str(page))


@pytest.mark.parametrize('copier', COPIERS)
@pytest.mark.parametrize('kind', PAGES)
def test_an_error_page_can_be_copied_and_pickled(kind: str, copier: str) -> None:
    page = PAGES[kind]()
    page.add_note('while rendering')
    assert_same(COPIERS[copier](page), page)


@pytest.mark.parametrize('copier', COPIERS)
@pytest.mark.parametrize(
    ('module', 'prefix'),
    [('flask', 'FlaskChameleon'), ('fastapi', 'FastAPIChameleon'), ('robyn', 'ChameleonRobyn')],
)
def test_the_integrations_error_pages_too(module: str, prefix: str, copier: str) -> None:
    pytest.importorskip(module)
    ours = importlib.import_module(f'chameleon_rs.{module}')
    generic = getattr(ours, f'{prefix}GenericException')('errors/500.pt', 503, 'boom', DATA)
    missing = getattr(ours, f'{prefix}NotFoundException')('gone', 'errors/gone.pt', DATA)
    for page in (generic, missing):
        assert_same(COPIERS[copier](page), page)
