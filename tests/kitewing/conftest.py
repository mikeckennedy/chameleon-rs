"""The one fixture the vendored contract suite takes from Kitewing's own `tests/conftest.py`
(commit `6e64fe6`): `unkept_log` and its filter, copied unmodified. The rest of that conftest
is Kitewing's test setup, which this lane doesn't need."""

import logging
from collections.abc import Iterator

import pytest


class Unkept(logging.Filter):
    """Makes each `kitewing` record's text as a handler would, its traceback included, then drops it before any
    handler sees it: Kitewing's logging runs as in production, and nothing keeps the record."""

    def filter(self, record: logging.LogRecord) -> bool:
        logging.Formatter().format(record)
        return False


@pytest.fixture
def unkept_log() -> Iterator[None]:
    """Kitewing's log records made and dropped, for the tests of what a request leaves alive (plan 015, steps 1 and 2).
    pytest's capture keeps every record, so a logged exception's traceback, the view's frame and what the frame holds
    live until the test ends, as under any handler that keeps records. pytest attaches its capture handlers, at the
    start of each phase, to the root logger and to every logger that doesn't propagate, so no arrangement of handlers
    made in a fixture keeps a record from them; a filter on the `kitewing` logger drops it before any handler runs."""
    log = logging.getLogger('kitewing')
    unkept = Unkept()
    log.addFilter(unkept)
    try:
        yield
    finally:
        log.removeFilter(unkept)
