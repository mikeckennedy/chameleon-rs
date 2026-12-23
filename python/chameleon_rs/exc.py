# Ported from Chameleon's src/chameleon/exc.py (the TemplateError hierarchy, RenderError,
# compute_source_marker, iter_source_marker_lines, ellipsify, ExceptionFormatter) and
# template.py (`BaseTemplate.render`'s error handler, as `render_error`), modified: the
# render error handler is called by the native render on its error path; `TemplateError`'s
# token defaults to empty; `UnsupportedError` and `InternalError` are chameleon-rs's own.
"""Exceptions raised by chameleon-rs."""

from __future__ import annotations

import itertools
import traceback
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any, Self

from chameleon_rs.config import SOURCE_EXPRESSION_MARKER_LENGTH
from chameleon_rs.tokenize import Token
from chameleon_rs.utils import create_formatted_exception, safe_native, value_repr


class TemplateError(Exception):
    """Base class for compile-time template errors (``ParseError``, ``CompilationError``, ``ExpressionError``).

    Carries the error message (``args[0]``) and the offending source ``token`` (``args[1]``),
    with ``filename``, ``location`` (``(line, column)``), and ``offset`` properties.
    Render-time exceptions are mixed with ``chameleon_rs.exc.RenderError`` instead.
    """

    args: tuple[str, Token]  # type: ignore[assignment]

    def __init__(self, msg: str, token: str = '') -> None:
        # (`token` defaults to empty here, for errors chameleon-rs raises without one.)
        if not isinstance(token, Token):
            token = Token(token, 0)

        Exception.__init__(self, msg, token)

    def __copy__(self) -> Self:
        inst = Exception.__new__(type(self))
        inst.args = self.args
        return inst

    def __str__(self) -> str:
        text = '%s\n\n' % self.args[0]  # noqa: UP031 - Chameleon's formatting
        text += ' - String:     "%s"' % safe_native(self.token)  # noqa: UP031

        if self.filename:
            text += '\n'
            text += ' - Filename:   %s' % self.filename  # noqa: UP031

        lineno, column = self.location
        text += '\n'
        text += ' - Location:   (line %d: col %d)' % (lineno, column)  # noqa: UP031

        lines: Iterable[str]
        if lineno and column:
            if self.token.source:
                lines = iter_source_marker_lines(self.token.source.splitlines(), self.token, lineno, column)
            elif self.filename and not self.filename.startswith('<'):
                lines = _file_marker_lines(self.filename, self.token, lineno, column)
            else:
                lines = ()

            # Prepend newlines.
            for line in lines:
                text += '\n' + safe_native(line)

        return text

    def __repr__(self) -> str:
        try:
            return f"{self.__class__.__name__}('{self.args[0]}', '{safe_native(self.token)}')"
        except AttributeError:
            return object.__repr__(self)

    @property
    def token(self) -> Token:
        return self.args[1]

    @property
    def filename(self) -> str:
        return self.token.filename

    @property
    def location(self) -> tuple[int, int]:
        return self.token.location

    @property
    def offset(self) -> int:
        return getattr(self.token, 'pos', 0)


class ParseError(TemplateError):
    """An error occurred during parsing (structural level)."""


class CompilationError(TemplateError):
    """An error occurred during compilation."""


class TranslationError(TemplateError):
    """An error occurred during translation."""


class LanguageError(CompilationError):
    """Incorrect usage of the template language."""


class ExpressionError(LanguageError):
    """An error occurred compiling an expression."""


class UnsupportedError(CompilationError, NotImplementedError):
    """Valid Chameleon that this version of chameleon-rs does not support yet."""


class InternalError(RuntimeError):
    """A bug in chameleon-rs (a Rust panic), raised instead of crashing the process."""


class RenderError(Exception):
    """An error raised during rendering.

    This class is used as a mixin which is added to the original exception.
    """


def compute_source_marker(line: str, column: int, expression: str, size: int) -> tuple[str, str]:
    """Computes source marker location string.

    >>> def test(l, c, e, s):
    ...     s, marker = compute_source_marker(l, c, e, s)
    ...     out = s + '\\n' + marker
    ...
    ...     # Replace dot with middle-dot to work around doctest ellipsis
    ...     print(out.replace('...', '···'))

    >>> test('foo bar', 4, 'bar', 7)
    foo bar
        ^^^

    >>> test('foo ${bar}', 4, 'bar', 10)
    foo ${bar}
          ^^^

    >>> test('  foo bar', 6, 'bar', 6)
    ··· oo bar
           ^^^

    >>> test('  foo bar baz  ', 6, 'bar', 6)
    ··· o bar ···
          ^^^

    The entire expression is always shown, even if ``size`` does not
    accommodate for it.

    >>> test('  foo bar baz  ', 6, 'bar baz', 10)
    ··· oo bar baz
           ^^^^^^^

    >>> test('      foo bar', 10, 'bar', 5)
    ··· o bar
          ^^^

    >>> test('      foo bar', 10, 'boo', 5)
    ··· o bar
          ^

    """

    s = line.lstrip()
    column -= len(line) - len(s)
    s = s.rstrip()

    try:
        i = s[column:].index(expression)
    except ValueError:
        # If we can't find the expression (this shouldn't happen), simply use a standard
        # size marker
        marker = '^'
    else:
        column += i
        marker = '^' * len(expression)

    if len(expression) > size:
        offset = column
        size = len(expression)
    else:
        window = (size - len(expression)) / 2.0
        f_offset = column - window
        f_offset -= min(3, max(0, column + window + len(expression) - len(s)))
        offset = int(f_offset)

    if offset > 0:
        s = s[offset:]
        r = s.lstrip()
        d = len(s) - len(r)
        s = '... ' + r
        column += 4 - d
        column -= offset

        # This also adds to the displayed length
        size += 4

    if len(s) > size:
        s = s[:size].rstrip() + ' ...'

    return s, column * ' ' + marker


def iter_source_marker_lines(source: Iterable[str], expression: str, line: int, column: int) -> Iterator[str]:
    for i, source_line in enumerate(source):
        if i + 1 != line:
            continue

        s, marker = compute_source_marker(source_line, column, expression, SOURCE_EXPRESSION_MARKER_LENGTH)

        yield ' - Source:     %s' % s  # noqa: UP031 - Chameleon's formatting
        yield '               %s' % marker  # noqa: UP031
        break


def _file_marker_lines(filename: str, expression: str, line: int, column: int) -> list[str]:
    """The source marker lines for ``line`` of the file ``filename``, or none if it can't be
    read. Chameleon opens the file with the locale's encoding and lets a decode error escape,
    so ``str()`` of the error raises and its message is lost; this decodes as UTF-8 with
    replacement characters instead (one per undecodable byte, so columns of a single-byte
    encoding still line up)."""
    try:
        with open(filename, encoding='utf-8', errors='replace') as f:
            return list(iter_source_marker_lines(f, expression, line, column))
    except (OSError, ValueError):
        return []


def ellipsify(string: str, limit: int) -> str:
    if len(string) > limit:
        return '... ' + string[-(limit - 4) :]

    return string


class ExceptionFormatter:
    """The ``__str__`` of a render error: the original message, then where it happened
    (expression, filename, location and, for files, the source line) and the template's
    arguments."""

    def __init__(
        self,
        errors: list[tuple[str, int, int, str, BaseException]],
        econtext: Mapping[str, object],
        rcontext: dict[str, Any],
        value_repr: Callable[[object], object],
    ) -> None:
        kwargs = rcontext.copy()
        kwargs.update(econtext)

        for name in tuple(kwargs):
            if name.startswith('__'):
                del kwargs[name]

        self._errors = errors
        self._kwargs = kwargs
        self._value_repr = value_repr

    def __call__(self) -> str:
        # (Chameleon lets an error raised while formatting escape, and `str()` of the render
        # error then fails with the original message lost; fall back to that message.)
        try:
            return self._format()
        except Exception:  # noqa: BLE001 - any failure: the original message instead
            if not self._errors:
                return ''
            exc = self._errors[-1][4]
            original = getattr(exc, '_original__str__', None)
            try:
                return original() if original is not None else str(exc)
            except Exception:  # noqa: BLE001 - a message that can't be shown at all
                return f'<{type(exc).__name__}: message could not be formatted>'

    def _format(self) -> str:
        # Format keyword arguments; consecutive arguments are indented for readability
        formatted_args = [f'{name}: {self._value_repr(value)}' for name, value in self._kwargs.items()]

        for index, string in enumerate(formatted_args[1:]):
            formatted_args[index + 1] = ' ' * 15 + string

        out = []

        for error in self._errors:
            expression, line, column, filename, exc = error

            if isinstance(exc, UnicodeDecodeError) and exc.object is not None:
                string = safe_native(exc.object)
                s, marker = compute_source_marker(
                    string, exc.start, string[exc.start : exc.end], SOURCE_EXPRESSION_MARKER_LENGTH
                )

                out.append(' - Stream:     %s' % s)  # noqa: UP031 - Chameleon's formatting
                out.append('               %s' % marker)  # noqa: UP031

            _filename = ellipsify(filename, 60) if filename else '<string>'

            out.append(' - Expression: "%s"' % expression)  # noqa: UP031
            out.append(' - Filename:   %s' % _filename)  # noqa: UP031
            out.append(' - Location:   (line %d: col %d)' % (line, column))  # noqa: UP031

            if filename and not filename.startswith('<') and line and column:
                out.extend(_file_marker_lines(filename, expression, line, column))

        out.append(' - Arguments:  %s' % '\n'.join(formatted_args))  # noqa: UP031

        if isinstance(exc.__str__, ExceptionFormatter):
            # This is a nested error that has already been wrapped. We must unwrap it before
            # trying to format it to prevent recursion
            # (`_original__str__` is set by `create_formatted_exception`.)
            exc = create_formatted_exception(exc, type(exc), exc._original__str__)  # ty: ignore[unresolved-attribute]
        formatted = traceback.format_exception_only(type(exc), exc)[-1]
        formatted_class = f'{type(exc).__name__}:'

        if formatted.startswith(formatted_class):
            formatted = formatted[len(formatted_class) :].lstrip()

        return '\n'.join(map(safe_native, [formatted, *out]))


def render_error(
    exc: BaseException,
    errors: list[tuple[str, int, int, str, BaseException]],
    econtext: Mapping[str, object],
    rcontext: dict[str, Any],
    builtins: Mapping[str, Any],
) -> BaseException:
    """`BaseTemplate.render`'s handler for an error that ended a render whose frames recorded
    where it happened: the exception to raise instead (its formatted copy), or ``exc`` itself if
    it already carries a formatter or cannot be copied."""
    if extended_formatter(exc, errors) or has_native_state(type(exc)):
        return exc
    template = builtins.get('__rs_template', builtins.get('template'))
    represent = getattr(template, 'value_repr', value_repr)
    new = formatted_copy(exc, errors, econtext, rcontext, represent)
    if new is not exc:
        # Raised inside Chameleon's `except` block, with the original traceback.
        new.__traceback__ = exc.__traceback__
        new.__context__ = exc
    return new


def extended_formatter(exc: BaseException, errors: list[tuple[str, int, int, str, BaseException]]) -> bool:
    """Whether ``exc`` already carries a formatter, which then also shows ``errors``."""
    formatter = exc.__str__
    if not isinstance(formatter, ExceptionFormatter):
        return False
    if errors is not formatter._errors:
        formatter._errors.extend(errors)
    return True


def formatted_copy(
    exc: BaseException,
    errors: list[tuple[str, int, int, str, BaseException]],
    econtext: Mapping[str, object],
    rcontext: dict[str, Any],
    value_repr: Callable[[object], object],
) -> BaseException:
    """A `RenderError` subclass of ``exc``'s class with the formatted message, or ``exc`` itself
    if it cannot be copied."""
    formatter = ExceptionFormatter(errors, econtext, rcontext, value_repr)
    try:
        return create_formatted_exception(exc, type(exc), formatter, RenderError)
    except TypeError:
        return exc


def has_native_state(cls: type[BaseException]) -> bool:
    """Whether instances of ``cls`` keep state in a native struct larger than its nearest
    builtin exception's (an extension module's exception class, such as a PyO3 class with
    fields: a web framework's HTTP error may keep its status there). The formatted copy
    (``create_formatted_exception``) is made with ``BaseException.__new__`` and copies only
    ``args`` and ``__dict__``: such an instance would lose that state, so it is raised as it is,
    unformatted. (Chameleon makes the broken copy.) A class defined in Python that grows the
    struct with ``__slots__`` is copied as Chameleon copies it, slots lost, so that the default
    stays Chameleon's."""
    for c, base in itertools.pairwise(cls.__mro__):
        if c.__module__ == 'builtins':
            return False
        if c.__basicsize__ > base.__basicsize__ and '__slots__' not in vars(c):
            return True
    return False
