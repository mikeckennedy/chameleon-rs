# Ported from Chameleon's src/chameleon/template.py (`BaseTemplate`, `BaseTemplateFile`,
# `get_package_versions`, `get_pkg_digest`, `_make_module_loader`) and zpt/template.py
# (`PageTemplate`, `PageTemplateFile`, `PageTextTemplate`, `PageTextTemplateFile`, `Macros`,
# `BOOLEAN_HTML_ATTRIBUTES`), modified: a template compiles to a native program instead of a
# Python module (`cook`), `render` calls it directly unless a `_render` function was set on
# the instance, `cook_check` is thread-safe, and `source` is a dump of the program.
"""The template classes: ``PageTemplate(body)``, ``PageTextTemplate(body)``, the
file-based ``PageTemplateFile(filename)`` / ``PageTextTemplateFile(filename)``, and their
bases ``BaseTemplate`` and ``BaseTemplateFile``, with Chameleon's configuration surface.

Configuration is passed as keyword arguments (they become instance attributes) or set as
class attributes on a subclass, as in Chameleon: ``auto_reload``, ``encoding``,
``boolean_attributes``, ``translate``, ``implicit_i18n_translate``,
``implicit_i18n_attributes``, ``on_error_handler``, ``strict``, ``trim_attribute_space``,
``restricted_namespace``, ``enable_data_attributes``, ``enable_comment_interpolation``,
``default_marker``, ``value_repr``, ``tokenizer``, ``debug``, ``keep_source``, ``keep_body``,
``extra_builtins``, ``expression_types``, ``default_expression``; for file templates also
``search_path``, ``package_name``, ``loader_class`` and ``prepend_relative_search_path``.
chameleon-rs adds ``strict_tags`` (opt-in): an unclosed element carrying TAL, METAL or i18n
attributes is a ``ParseError`` at its start tag.
"""

from __future__ import annotations

import asyncio
import builtins as builtins_module
import copy
import datetime
import hashlib
import importlib
import logging
import os
import pathlib
import tempfile
import threading
import types
from collections.abc import Callable, Collection, Iterable, Mapping
from functools import partial
from operator import is_
from typing import Any, ClassVar, Optional

from chameleon_rs._native import (
    DEFAULT_MARKER,
    Macro,
    MacroInclude,
    Program,
    RenderAwaitable,
    Scope,
    render_page,
    render_page_async,
)
from chameleon_rs._surrogates import map_surrogates, surrogate_error
from chameleon_rs.astutil import Symbol
from chameleon_rs.codegen import reverse_builtin_map
from chameleon_rs.compiler import ExpressionEngine
from chameleon_rs.config import AUTO_RELOAD, CACHE_DIRECTORY, DEBUG_MODE, EAGER_PARSING, STRICT_TAGS
from chameleon_rs.exc import (
    ExceptionFormatter,  # noqa: F401 - Chameleon's module has these three
    RenderError,  # noqa: F401
    TemplateError,
    extended_formatter,
    formatted_copy,
)
from chameleon_rs.i18n import simple_translate
from chameleon_rs.loader import MemoryLoader, ModuleLoader, TemplateLoader, import_package_resource, search_paths
from chameleon_rs.partials import PartialRenderer
from chameleon_rs.tal import RepeatDict
from chameleon_rs.tales import (
    ExistsExpr,
    ExpressionParser,
    ImportExpr,
    NotExpr,
    ProxyExpr,
    PythonExpr,
    StringExpr,
    StructureExpr,
    native_types,
)
from chameleon_rs.utils import (
    DebuggingOutputStream,
    create_formatted_exception,  # noqa: F401 - see `ExceptionFormatter`
    detect_encoding,
    join,
    read_bytes,
    read_xml_encoding,
    value_repr,
)

log = logging.getLogger('chameleon.template')

# Seconds a render or a copy waits for what another thread's `cook` override does after `BaseTemplate.cook`.
COOK_WAIT = 5.0

BOOLEAN_HTML_ATTRIBUTES = [
    # From http://www.w3.org/TR/xhtml1/#guidelines (C.10)
    'compact',
    'nowrap',
    'ismap',
    'declare',
    'noshade',
    'checked',
    'disabled',
    'readonly',
    'multiple',
    'selected',
    'noresize',
    'defer',
]

# chameleon-rs only, not a default: Chameleon's list plus HTML5's boolean attributes, the set
# z3c.pt (Zope, Plone) uses, from https://html.spec.whatwg.org/multipage/indices.html#attributes-3.
# `boolean_attributes = HTML5_BOOLEAN_ATTRIBUTES` renders `required="required"` instead of
# `required="True"`.
HTML5_BOOLEAN_ATTRIBUTES = frozenset(
    {
        *BOOLEAN_HTML_ATTRIBUTES,
        'allowfullscreen',
        'async',
        'autofocus',
        'autoplay',
        'controls',
        'default',
        'formnovalidate',
        'inert',
        'itemscope',
        'loop',
        'muted',
        'nomodule',
        'novalidate',
        'open',
        'playsinline',
        'required',
        'reversed',
        'shadowrootclonable',
        'shadowrootdelegatesfocus',
        'shadowrootserializable',
    }
)

# Settings that change the compiled program, passed to the native `Program`.
PROGRAM_OPTIONS = (
    'implicit_i18n_translate',
    'implicit_i18n_attributes',
    'trim_attribute_space',
    'enable_data_attributes',
    'enable_comment_interpolation',
    'restricted_namespace',
    'strict',
    'strict_tags',
)


def safe_get_package_version(name: str) -> Optional[str]:
    import importlib.metadata  # imported when used: ~6 ms at startup

    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def get_package_versions() -> list[tuple[str, str]]:
    import importlib.metadata  # imported when used

    distributions = importlib.metadata.packages_distributions().values()
    versions = {x: safe_get_package_version(x) or '' for x in sum(distributions, [])}  # noqa: RUF017 - as in Chameleon
    return sorted(versions.items())


_pkg_digest: Any = None


def get_pkg_digest() -> Any:
    global _pkg_digest
    if _pkg_digest is None:
        digest = hashlib.sha1(__name__.encode('utf-8'))
        for name, version in get_package_versions():
            digest.update(name.encode('utf-8'))
            digest.update(version.encode('utf-8'))
        # Once it is complete: another thread uses whatever it finds here.
        _pkg_digest = digest
    return _pkg_digest.copy()


def _make_module_loader() -> ModuleLoader:
    remove = False
    if CACHE_DIRECTORY:
        path = CACHE_DIRECTORY
    else:
        path = tempfile.mkdtemp()
        remove = True

    return ModuleLoader(path, remove)


class TemplateLock:
    """A file template's lock: an ``RLock``, which can't be copied itself. A deep copy of the
    template gets a new one."""

    __slots__ = ('acquire', 'release')

    def __init__(self) -> None:
        lock = threading.RLock()
        self.acquire = lock.acquire
        self.release = lock.release

    def __enter__(self) -> None:
        self.acquire()

    def __exit__(self, *exc_info: object) -> None:
        self.release()

    def __deepcopy__(self, memo: dict[int, Any]) -> TemplateLock:
        return TemplateLock()


class Compiled(tuple[Program, dict[str, Any]]):
    """One compilation of a template: ``(program, builtins)``, never changed.

    A deep copy of the template shares it, values of the builtins included, as in Chameleon,
    where they are part of the compiled function: until it is compiled again, the copy's
    ``template`` and ``macros`` builtins are the original's."""

    __slots__ = ()

    def __deepcopy__(self, memo: dict[int, Any]) -> Compiled:
        program, builtins = self
        template = memo.get(id(builtins.get('__rs_template')))
        if template is None:
            return self
        # What isn't Chameleon's belongs to the copy: whose `value_repr` formats an error, and
        # the template partials are looked for from.
        builtins = {**builtins, '__rs_template': template}
        renderer = builtins.get('render_partial')
        if isinstance(renderer, PartialRenderer):
            builtins['render_partial'] = copy.deepcopy(renderer, memo)
        return Compiled((program, builtins))


# Caches on an instance, filled in again when used: a copy starts without them. They can hold
# what the template's class has (a translator, say), which a deep copy must not try to copy.
INSTANCE_CACHES = ('_defaults_state', '_encoded', '_partial_cache', '_rs_settings')


def copied_state(state: Any) -> Any:
    """A template's state (``__getstate__``, or a subclass's) as its copy gets it."""
    if isinstance(state, tuple) and len(state) == 2:
        # With the values of a subclass's `__slots__`.
        return copied_state(state[0]), state[1]
    if not isinstance(state, dict):
        return state
    # A new dict: the state is the template's own `__dict__`, which other threads add to.
    state = state.copy()
    for name in INSTANCE_CACHES:
        state.pop(name, None)
    # Only ours: a subclass may have a `_lock` of its own.
    if isinstance(state.get('_lock'), TemplateLock):
        state['_lock'] = TemplateLock()
    # Set when `cook` copies its own template; nothing is compiling the copy.
    state.pop('_cooking', None)
    return state


class BaseTemplate:
    """Template base class.

    Takes a string input which must be one of the following:

    - a string;
    - a utf-8 encoded byte string;
    - a byte string for an XML document that defines an encoding in the document preamble;
    - an HTML document that specifies the encoding via the META tag.

    Note that the template input is decoded, parsed and compiled on initialization.
    """

    default_encoding = 'utf-8'
    default_content_type: Optional[str] = None

    # Strictly informational: used in exception formatting.
    filename: Any = '<string>'

    _cooked = False

    # Chameleon compiles templates into Python modules through its `loader`; chameleon-rs
    # compiles them natively and keeps the attribute for code that inspects it.
    loader: ModuleLoader | MemoryLoader
    if DEBUG_MODE or CACHE_DIRECTORY:
        loader = _make_module_loader()
    else:
        loader = MemoryLoader()

    output_stream_factory: type[list[str]]
    if DEBUG_MODE:
        output_stream_factory = DebuggingOutputStream
    else:
        output_stream_factory = list

    debug = DEBUG_MODE

    # Symbols available to every expression of the template (a render keyword of the same
    # name overrides them); updated with ``extra_builtins`` when the template compiles.
    builtins: ClassVar[dict[str, Any]] = {}
    extra_builtins: ClassVar[dict[str, Any]] = {}

    engine: Any = None

    # When ``strict`` is set, expressions must be valid at compile time. When not set, this
    # is only required at evaluation time.
    strict = True

    # How values are shown in a formatted render error.
    value_repr: ClassVar[Callable[[object], object]] = staticmethod(value_repr)

    source: Optional[str]

    def __init__(self, body: Optional[str | bytes] = None, **config: Any) -> None:
        self.__dict__.update(config)

        if body is not None:
            self.write(body)

        # This is only necessary if the ``debug`` flag was passed as a keyword argument
        if self.__dict__.get('debug') is True:
            self.loader = _make_module_loader()

    def __call__(self, **kwargs: Any) -> Any:
        # A method of its own, as in Chameleon: the interpreter's stack depth at the render
        # matters for where deep macro recursion fails (`Errors::frame_budget`).
        return self.render(**kwargs)

    def __repr__(self) -> str:
        return f'<{self.__class__.__name__} {self.filename}>'

    def __reduce_ex__(self, protocol: Any) -> Any:
        # For `copy.copy` and `copy.deepcopy`.
        reduced = super().__reduce_ex__(protocol)
        if isinstance(reduced, str) or len(reduced) < 3:
            return reduced
        return (*reduced[:2], copied_state(reduced[2]), *reduced[3:])

    @property
    def keep_body(self) -> bool:
        # By default, we only save the template body if we're in debugging mode.
        return self.__dict__.get('keep_body', DEBUG_MODE)  # type: ignore[no-any-return]

    @property
    def keep_source(self) -> bool:
        # By default, we only save the program dump if we're in debugging mode.
        return self.__dict__.get('keep_source', DEBUG_MODE)  # type: ignore[no-any-return]

    def cook(self, body: str) -> None:
        """Compiles ``body`` (decoded already)."""
        builtins_dict = self.builtins.copy()
        builtins_dict.update(self.extra_builtins)
        try:
            program = self._compile_program(body, builtins_dict)
        except TemplateError as exc:
            # normalize to str
            exc.token.filename = str(self.filename)
            raise
        # For the native render's error handler (`exc.render_error`), which formats with this
        # template's `value_repr`, as Chameleon's `self.value_repr`: the `template` builtin
        # can't be relied on (z3c.pt's builtins have none, and Zope passes its own
        # `template`). Added after compiling, so expressions don't see it.
        builtins_dict['__rs_template'] = self
        previous = self.__dict__.get('_compiled')
        if previous is not None:
            self._keep_removed_macros(previous, program)
        # One attribute read by renders and macro lookups, so a reload in another thread can
        # never pair one compilation's program with another's builtins.
        self._compiled = Compiled((program, builtins_dict))
        self._program = program
        self._cooked = True

        if self.keep_body:
            self.body = body
        if self.keep_source:
            # A readable dump of the compiled program, not generated Python code.
            self.source = program.dump()

    def _keep_removed_macros(self, previous: Compiled, program: Program) -> None:
        """Chameleon's ``cook`` sets each macro's function on the template (``_render_<name>``)
        and never removes one, so a macro the new source no longer defines (a reload, or
        pyramid_chameleon's ``cook``) still renders its last compilation, and ``macros.names``
        lists every name in the order it was first defined. Kept here: name -> the last
        compilation that defined it, for the names the new program lacks."""
        names = program.macro_names
        defined = set(names)
        removed = {name: compiled for name, compiled in self._removed_macros.items() if name not in defined}
        for name in previous[0].macro_names:
            if name not in defined:
                removed[name] = previous
        order = self._macro_order or tuple(previous[0].macro_names)
        seen = set(order)
        # Set before `_compiled`: a lookup that reads the new program finds these too.
        self._removed_macros = removed
        self._macro_order = order + tuple(name for name in names if name not in seen)

    _removed_macros: dict[str, Compiled] = {}  # noqa: RUF012 - replaced, never mutated
    _macro_order: tuple[str, ...] = ()

    def _compile_program(self, body: str, builtins: Mapping[str, Any]) -> Program:
        self.parse(body)
        raise NotImplementedError('Must be implemented by subclass.')

    def cook_check(self) -> Optional[bool]:
        assert self._cooked
        return None

    def parse(self, body: str) -> Any:
        raise NotImplementedError('Must be implemented by subclass.')

    def _render(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError('Must be implemented by subclass.')

    def render(self, **__kw: Any) -> str:
        """Chameleon's render: the template's ``_render(stream, econtext, rcontext, ...)``
        function writes to a stream, and an error is re-raised formatted. ``PageTemplate``
        renders natively instead, unless an instance has a ``_render`` function of its own."""
        econtext = Scope(__kw)
        rcontext: dict[str, Any] = {}
        self.cook_check()
        stream = self.output_stream_factory()
        target_language = __kw.get('target_language')
        try:
            self._render(stream, econtext, rcontext, target_language=target_language)
        except RecursionError:
            raise
        except BaseException as caught:
            errors = rcontext.get('__error__')
            if not errors or extended_formatter(caught, errors):
                raise
            exc = formatted_copy(caught, errors, econtext, rcontext, self.value_repr)
            # Raised inside the `except` block, with the original traceback, as Chameleon does.
            raise exc.with_traceback(caught.__traceback__)

        return join(stream)

    async def render_async(self, **__kw: Any) -> str:
        """``render`` as a coroutine. A template with a render function of its own (Chameleon's
        protocol) renders synchronously; ``PageTemplate`` suspends on awaitable values."""
        return self.render(**__kw)

    def write(self, body: str | bytes) -> None:
        encoding: Optional[str]
        if isinstance(body, bytes):
            body, encoding, content_type = read_bytes(body, self.default_encoding)
        elif body.startswith('<?xml'):
            content_type = 'text/xml'
            encoding = read_xml_encoding(body.encode('utf-8'))
        else:
            content_type, encoding = detect_encoding(body, self.default_encoding)

        self.content_type = content_type or self.default_content_type
        self.content_encoding = encoding

        self.cook(body)

    def digest(self, body: str, names: Collection[str]) -> str:
        class_name = type(self).__name__.encode('utf-8')
        sha = get_pkg_digest()
        sha.update(body.encode('utf-8', 'ignore'))
        sha.update(class_name)
        digest: str = sha.hexdigest()

        filename = str(self.filename)
        if filename and filename != BaseTemplate.filename:
            digest = os.path.splitext(filename)[0] + '-' + digest

        return digest


class BaseTemplateFile(BaseTemplate):
    """File-based template base class: compiled on first use, and again when the file
    changed if ``auto_reload`` is set.

    Relative path names are supported only when a template loader is provided as the
    ``loader`` parameter.
    """

    # Auto reload is not enabled by default because it's a significant performance hit
    auto_reload = AUTO_RELOAD

    # Guards compiling; an instance gets its own in `__init__`.
    _lock = TemplateLock()

    _v_last_read: Optional[float] = None

    # Set while `cook` runs: an override may have more to do after `BaseTemplate.cook` has set
    # `_cooked` (pyramid_chameleon's then sets `_render`, for `page#macro.pt`).
    _cooking = False

    def __init__(
        self,
        filename: str | os.PathLike[str],
        auto_reload: Optional[bool] = None,
        package_name: Optional[str] = None,
        post_init_hook: Optional[Callable[[], object]] = None,
        **config: Any,
    ) -> None:
        self._lock = TemplateLock()
        if package_name is None:
            # Normalize filename
            filename = os.path.abspath(os.path.normpath(os.path.expanduser(filename)))
        self.package_name = package_name
        self.filename = filename

        # Override reload setting only if value is provided explicitly
        if auto_reload is not None:
            self.auto_reload = auto_reload

        super().__init__(**config)

        if post_init_hook is not None:
            post_init_hook()

        if EAGER_PARSING:
            self.cook_check()

    def __reduce_ex__(self, protocol: Any) -> Any:
        # Not copied halfway through a reload on another thread. But that thread's `cook` override
        # may be waiting for this copy, so not for ever, as in `cook_check`.
        acquired = self._lock.acquire(timeout=COOK_WAIT)
        try:
            return super().__reduce_ex__(protocol)
        finally:
            if acquired:
                self._lock.release()

    def cook_check(self) -> bool:
        """Compiles the template if it is not compiled yet, or (with ``auto_reload``) if its
        file changed since it was read; returns whether it compiled. Thread-safe: one thread
        compiles while the others wait, and a render never sees a half-updated template (except
        when what a ``cook`` override does after its base's takes over ``COOK_WAIT`` seconds).

        The lock is per template: a ``cook`` override that compiles another template (for
        example by looking up its macros) can deadlock with a thread doing the reverse."""
        if self.auto_reload:
            mtime = self.mtime()
            if mtime != self._v_last_read:
                with self._lock:
                    # Again under the lock: a thread that read the time before another
                    # reloaded the file must not set it back to the older one.
                    mtime = self.mtime()
                    if mtime != self._v_last_read:
                        # In this order: a thread that sees the new time must see that the
                        # template isn't compiled, and wait for the lock.
                        self._cooked = False
                        self._v_last_read = mtime
                        return self._cook_locked()

        if self._cooked is False:
            with self._lock:
                return self._cook_locked()

        if self._cooking and self._lock.acquire(timeout=COOK_WAIT):
            # Another thread's `cook` override is still at work (or this one's: the lock lets it
            # through). Not for ever: two overrides may be waiting for each other's macros here.
            self._lock.release()

        return False

    def _cook_locked(self) -> bool:
        if self._cooked is not False:
            return False
        body = self.read()
        log.debug('cooking %r (%d bytes)...', self.filename, len(body))
        self._cooking = True
        try:
            self.cook(body)
        finally:
            self._cooking = False
        return True

    def mtime(self) -> float:
        filename = self.filename
        if self.package_name is not None:
            with import_package_resource(self.package_name) as path:
                joined = path.joinpath(filename)
                if isinstance(joined, pathlib.Path):
                    return joined.stat().st_mtime

                # Assume this is a zip-like path object (a `zipfile.Path`: `at` and `root` are
                # not part of the `Traversable` protocol):
                filename = joined.at  # ty: ignore[unresolved-attribute]
                timetuple = path.root.getinfo(filename).date_time  # ty: ignore[unresolved-attribute]
                return datetime.datetime(*timetuple).timestamp()
        try:
            return os.path.getmtime(filename)
        except OSError:
            return 0

    def read(self) -> str:
        if self.package_name is not None:
            with import_package_resource(self.package_name) as files:
                path = files.joinpath(self.filename)
                data = path.read_bytes()
        else:
            with open(self.filename, 'rb') as f:
                data = f.read()

        body, encoding, content_type = read_bytes(data, self.default_encoding)

        self.content_type = content_type or self.default_content_type
        self.content_encoding = encoding

        return body

    def _get_filename(self) -> Any:
        return self.__dict__.get('filename')

    def _set_filename(self, filename: Any) -> None:
        # Not during a compile, which would then mark the old file's program as this one's.
        with self._lock:
            self.__dict__['filename'] = filename
            self._v_last_read = None
            self._cooked = False

    filename = property(_get_filename, _set_filename)  # type: ignore[assignment]


class Macros:
    """The ``macros`` template builtin: ``macros['name']`` is the macro defined with
    ``metal:define-macro="name"`` (a ``KeyError`` if there is none)."""

    __slots__ = ('_cache', 'template')

    def __init__(self, template: PageTemplate) -> None:
        self.template = template
        # name -> (program, macro): a lookup is cached until the template is compiled again.
        self._cache: dict[str, tuple[Program, Macro]] = {}

    def __reduce_ex__(self, protocol: Any) -> Any:
        # For `copy`: without the cache, which renders on other threads add to.
        reduced = super().__reduce_ex__(protocol)
        if isinstance(reduced, tuple) and len(reduced) > 2:
            # The state of a class with `__slots__`: its `__dict__` (a subclass's) and the slots.
            state = reduced[2]
            if isinstance(state, tuple) and len(state) == 2 and isinstance(state[1], dict) and '_cache' in state[1]:
                return (*reduced[:2], (state[0], {**state[1], '_cache': {}}), *reduced[3:])
        return reduced

    def __getitem__(self, name: str) -> Macro:
        # Chameleon looks the function up as `_render_<name>`, with `-` replaced; it defined
        # each macro's function under its name with every non-word character replaced.
        name = name.replace('-', '_')
        template = self.template
        template.cook_check()
        while True:
            compiled = template._compiled
            program, builtins = compiled
            removed = template._removed_macros
            if removed and name in removed and name not in program.macro_names:
                # Defined by an earlier compilation only: Chameleon still renders it.
                program, builtins = removed[name]
            cached = self._cache.get(name)
            if cached is not None and cached[0] is program:
                return cached[1]
            try:
                macro = Macro(program, name, builtins)
            except KeyError:
                if template._compiled is compiled:
                    raise
                # Compiled again between the two reads above, and the macro is back.
                continue
            self._cache[name] = (program, macro)
            return macro

    @property
    def names(self) -> list[str]:
        template = self.template
        template.cook_check()
        # After a recompilation, every name ever defined, as Chameleon lists them.
        return list(template._macro_order or template._program.macro_names)


def marker_value(node: Any) -> Any:
    """The object a ``default_marker`` setting stands for: Chameleon takes an AST node
    (``Symbol(obj)`` by default). A ``Symbol``'s object must be importable, as Chameleon's
    generated module imports it: ``TypeError`` for an object without a ``__name__``,
    ``ImportError`` if its module does not have it."""
    kind = type(node).__name__
    if kind == 'Symbol':
        return importable(node.value)
    if kind == 'Builtin':
        return getattr(builtins_module, node.id)
    if kind == 'Constant':
        return node.value
    return DEFAULT_MARKER if node is None else node


def importable(value: Any) -> Any:
    if value is DEFAULT_MARKER or isinstance(value, types.ModuleType):
        return value
    if not hasattr(value, '__name__'):
        raise TypeError(value)
    if reverse_builtin_map.get(value) is not None:
        return value
    module = importlib.import_module(value.__module__)
    try:
        return getattr(module, value.__name__)
    except AttributeError:
        msg = f'cannot import name {value.__name__!r} from {value.__module__!r}'
        raise ImportError(msg, name=value.__module__) from None


class PageTemplate(BaseTemplate):
    """Constructor for the page template language, rendered by the Rust VM.

    Takes a string input as the only positional argument::

      template = PageTemplate("<div>Hello, ${name}.</div>")

    Output is of type ``str``. See the module docs for the configuration keywords.

    Every template has the builtin ``render_partial(path, **kwargs)`` (see
    ``chameleon_rs.partials``), which a render keyword or ``extra_builtins`` entry of the same
    name overrides.
    """

    expression_types: ClassVar[dict[str, Any]] = {
        'python': PythonExpr,
        'string': StringExpr,
        'not': NotExpr,
        'exists': ExistsExpr,
        'import': ImportExpr,
        'structure': StructureExpr,
    }

    default_expression = 'python'
    default_content_type = 'text/html'

    translate: Any = staticmethod(simple_translate)

    encoding: Optional[str] = None

    boolean_attributes: Optional[Collection[str]] = None

    mode = 'xml'

    implicit_i18n_translate = False

    implicit_i18n_attributes: Collection[str] = frozenset()

    trim_attribute_space = False

    enable_data_attributes = False

    enable_comment_interpolation = True

    on_error_handler: Optional[Callable[[BaseException], object]] = None

    restricted_namespace = True

    # chameleon-rs (opt-in): a start tag carrying TAL, METAL or i18n attributes that is never
    # closed raises ``ParseError`` at that tag, instead of compiling to an empty element whose
    # attributes miss the content after it. Default: ``CHAMELEON_STRICT_TAGS``.
    strict_tags = STRICT_TAGS

    tokenizer: Optional[Callable[..., Iterable[str]]] = None

    default_marker: Any = Symbol(DEFAULT_MARKER)

    # chameleon-rs (opt-in): in ``render_async``, native partials called with an awaitable
    # argument render concurrently, each in a task of its own.
    concurrent = False

    _defaults_state: Optional[tuple[tuple[Any, ...], dict[str, Any]]] = None
    _encoded: Optional[tuple[tuple[Any, ...], dict[str, Any]]] = None

    # `body` is any type: in PageTemplateFile's MRO this passes the filename on.
    def __init__(self, body: Any, **config: Any) -> None:
        self.macros = Macros(self)
        self._partial_renderer = PartialRenderer(self)
        super().__init__(body, **config)

    def __getitem__(self, name: str) -> Macro:
        return self.macros[name]

    @property
    def engine(self) -> Callable[[], ExpressionEngine]:  # ty: ignore[invalid-property-type-override]
        """Chameleon's expression engine factory for this template's expression types.

        Used by code that evaluates expressions dynamically, such as
        ``ExpressionEvaluator(template.engine, builtins)`` in z3c.pt for ``path()`` and
        ``exists()`` inside ``python:`` expressions. chameleon-rs compiles the template itself
        natively and doesn't use it.
        """
        return partial(ExpressionEngine, self.expression_parser, default_marker=self.default_marker)

    @property
    def expression_parser(self) -> ExpressionParser:
        """Chameleon's parser for this template's ``expression_types`` and ``default_expression``."""
        return ExpressionParser(self.expression_types, self.default_expression)

    # Read-only here, a writable class attribute in BaseTemplate: as in Chameleon.
    @property
    def builtins(self) -> dict[str, Any]:  # ty: ignore[invalid-property-type-override]
        """The template builtins: names every expression can use (overridden by render keywords)."""
        return self._builtins()

    def _builtins(self) -> dict[str, Any]:
        return {'template': self, 'macros': self.macros, 'nothing': None, 'render_partial': self._partial_renderer}

    def parse(self, body: str) -> Any:
        raise NotImplementedError('chameleon-rs compiles templates natively; there is no program tree in Python.')

    def _compile_program(self, body: str, builtins: Mapping[str, Any]) -> Program:
        """`PageTemplate.parse` and the compiler: HTML boolean attributes and newline
        normalization unless the content type is XML."""
        boolean_attributes = self.boolean_attributes
        if self.content_type != 'text/xml':
            if boolean_attributes is None:
                boolean_attributes = BOOLEAN_HTML_ATTRIBUTES
            body = body.replace('\r\n', '\n').replace('\r', '\n')
        token_lengths = None
        tokenizer = self.tokenizer
        if tokenizer is not None:
            # The parser takes the tokens as consecutive slices of one source: the tokens
            # joined (the body itself when they cover it, as Chameleon's tokenizers do).
            tokens = list(tokenizer(body, self.filename))
            body = ''.join(tokens)
            token_lengths = [len(t) for t in tokens]
        marker = marker_value(self.default_marker)
        options = {name: getattr(self, name) for name in PROGRAM_OPTIONS}
        body, surrogate_base = map_surrogates(body)
        if surrogate_base is not None:
            options['surrogate_base'] = surrogate_base
        try:
            return Program(
                body,
                str(self.filename),
                expression_types=native_types(self.expression_types, self._markdown_profiles()),
                default_expression=self.default_expression,
                builtins=sorted(builtins),
                fast_path=self.__dict__.get('_fast_path', True),
                default_marker=marker,
                token_lengths=token_lengths,
                mode=self.mode,
                boolean_attributes=boolean_attributes or (),
                **options,
            )
        except UnicodeEncodeError as exc:
            if exc.object is not body:
                raise
            raise surrogate_error(body, exc.start) from None

    def _markdown_profiles(self) -> Optional[Mapping[str, Any]]:
        """The ``markdown:`` profiles this template compiles with (``None``: the process-wide
        ones, ``chameleon_rs.configure(markdown=...)``). ``chameleon_rs.kitewing`` gives its
        templates their ``Templates`` object's own."""
        return None

    @property
    def include(self) -> MacroInclude | Callable[..., Any]:
        """The whole template as a macro (``metal:use-macro="template"``).

        Chameleon's ``include(stream, econtext, rcontext, ...)``, which renders the main
        function into ``stream``.
        """
        self.cook_check()
        # A render function set on the instance is what Chameleon's `include` calls: with
        # pyramid_chameleon's `macro=` (set in `cook`) the template used as a macro is that
        # one macro, not the whole template.
        # Whatever it was set to: `None` is called and raises, as in Chameleon.
        if '_render' in self.__dict__:
            return self.__dict__['_render']
        program, builtins = self._compiled
        return Macro(program, None, builtins).include

    def _render(self, *args: Any, **kwargs: Any) -> None:
        # Chameleon's compiled render function: `(stream, econtext, rcontext, domain=None,
        # context=None, target_language=None)`. Not through `include`, which is the instance's
        # own `_render` once one is set: a wrapper around this method would call itself.
        self.cook_check()
        program, builtins = self._compiled
        Macro(program, None, builtins).include(*args, **kwargs)

    def _render_defaults(
        self, encoding: Optional[str], translate: Optional[Callable[..., Any]], settings: tuple[Any, Any, Any]
    ) -> dict[str, Any]:
        # `settings`: the template's (translate, encoding, on_error_handler) as the caller read
        # them for its cache's key. Read again here, they could be another thread's new ones,
        # which the cache would then keep under the old key.
        own_translate, own_encoding, on_error_handler = settings
        if translate is None:
            translate = own_translate

            # This should not be necessary, but Chameleon includes it for backward
            # compatibility.
            if translate is None:
                translate = type(self).translate

        encoding = encoding if encoding is not None else own_encoding
        decode: Callable[[bytes], str]
        if encoding is not None:
            txl = translate

            def translate(
                msgid: str | bytes, txl: Callable[..., Any] = txl, encoding: str = encoding, **kwargs: Any
            ) -> str:
                if isinstance(msgid, bytes):
                    msgid = bytes.decode(msgid, encoding)
                return txl(msgid, **kwargs)  # type: ignore[no-any-return]

            if txl is simple_translate:
                # For a value that is not bytes this is `simple_translate` itself: the native
                # conversion takes its fast path (chameleon_partials and the integrations
                # render with `encoding='utf-8'`).
                translate.__chameleon_rs_simple__ = True  # ty: ignore[unresolved-attribute] - a function attribute

            def decode(inst: bytes, encoding: str = encoding) -> str:
                return bytes.decode(inst, encoding, 'ignore')
        else:
            decode = bytes.decode

        return {
            '__translate': translate,
            '__decode': decode,
            '__on_error_handler': on_error_handler,
            'target_language': None,
        }

    def render(self, encoding: Optional[str] = None, **kw: Any) -> str:
        """Render template to string.

        If provided, the ``encoding`` argument overrides the template default value.
        Additional keyword arguments are passed as template variables; ``translate``
        overrides the template's translation function and ``target_language`` is the
        language passed to it when no ``i18n:target`` applies.
        """
        # `render_page` is native. It calls back `_render_defaults` (unless cached) or
        # `_encoded_defaults`, then `cook_check`, then `_render_protocol` if the instance has a
        # `_render`. The order matters: compiling may set one (pyramid_chameleon's `macro=` does,
        # in `cook`).
        return render_page(self, encoding, kw)  # type: ignore[no-any-return]

    async def render_async(self, encoding: Optional[str] = None, *, offload: bool = False, **kw: Any) -> str:
        """Render template to string, awaiting awaitable values.

        The same as ``render``, except that when an expression's final value is awaitable (a
        coroutine, a task, a future, anything ``await`` accepts), the render suspends until the
        value is awaited and continues with its result. Values inside an expression are not
        awaited (``coro().title`` is the coroutine's attribute), and a condition is tested on
        the awaited value. An error raised by an awaited value is raised where the expression
        is, so ``tal:on-error`` handles it; cancellation passes through.

        Opt-in concurrency: calls of ``@chameleon_rs.concurrent`` helpers written as a whole
        ``${...}`` are awaited concurrently, and with the template setting ``concurrent=True``
        native partials called with an awaitable argument render concurrently (see
        ``chameleon_rs.concurrent``).

        Experimental, opt-in: ``offload=True`` runs ``render`` (synchronous: awaitable values
        are not awaited) in the event loop's default executor, a worker thread, and awaits it.
        On a free-threaded build renders then run in parallel with the event loop and each
        other; on a GIL build it helps only renders dominated by long text, whose escaping
        releases the GIL. ``offload`` is an argument here, so it can't be a template variable.
        """
        return await render_async_with(self, encoding, kw, self.concurrent, offload)

    def _encoded_defaults(self, encoding: Optional[str], translate: Optional[Callable[..., Any]]) -> dict[str, Any]:
        """The defaults for an `encoding` or `translate` argument, kept while the arguments and
        the settings they depend on are the same (chameleon_partials passes `encoding`)."""
        settings = (self.translate, self.encoding, self.on_error_handler)
        key = (encoding, translate, *settings)
        cached = self._encoded
        # By identity: equal but distinct translators (one per language) are different.
        if cached is not None and len(cached[0]) == len(key) and all(map(is_, cached[0], key)):
            return cached[1]
        defaults = self._render_defaults(encoding, translate, settings)
        self._encoded = (key, defaults)
        return defaults

    def _render_protocol(self, kw: dict[str, Any], defaults: Mapping[str, Any]) -> str:
        # A render function set on the instance: Chameleon's protocol.
        for name, value in defaults.items():
            kw.setdefault(name, value)
        if 'repeat' not in kw:
            kw['repeat'] = RepeatDict({})
        return BaseTemplate.render(self, **kw)

    def digest(self, body: str, names: Collection[str]) -> str:
        hex_digest = super().digest(body, names)
        digest = hashlib.sha256(hex_digest.encode('utf-8'))
        digest.update(';'.join(names).encode('utf-8'))

        for attr in ('trim_attribute_space', 'implicit_i18n_translate', 'strict'):
            v = getattr(self, attr)
            digest.update((f';{attr}={v}').encode('ascii'))
        if self.strict_tags:
            # Only when set, so the default digest stays Chameleon's.
            digest.update(b';strict_tags=True')

        return digest.hexdigest()[:32]


async def render_async_with(
    template: PageTemplate, encoding: Optional[str], kw: dict[str, Any], concurrent: bool, offload: bool = False
) -> str:
    """``PageTemplate.render_async`` with ``concurrent`` and ``offload`` given (the
    integrations' per-view settings)."""
    if type(template).render not in BASE_RENDERS:
        # A subclass's own `render` (adding defaults, post-processing): honoured, as
        # synchronous (awaitable values are not awaited).
        return await render_overridden(template, encoding, kw, offload)  # type: ignore[no-any-return]
    if offload:
        # `to_thread`, not `run_in_executor`: the worker sees the caller's context variables
        # (a request's, a framework's current app, tracing).
        return await asyncio.to_thread(PageTemplate.render, template, encoding, **kw)  # type: ignore[no-any-return]
    result = render_page_async(template, encoding, kw, bool(concurrent))
    if isinstance(result, RenderAwaitable):
        return await result  # type: ignore[no-any-return]
    return result  # type: ignore[no-any-return]


async def render_overridden(template: PageTemplate, encoding: Optional[str], kw: dict[str, Any], offload: bool) -> Any:
    """The template's own `render` (a subclass's), in a worker thread with `offload`."""
    call = partial(template.render, **kw) if encoding is None else partial(template.render, encoding, **kw)
    if offload:
        return await asyncio.to_thread(call)
    return call()


class PageTemplateFile(PageTemplate, BaseTemplateFile):
    """File-based page template loaded from ``filename`` when first used.

    With ``package_name``, ``filename`` is read from that package's resources.
    File templates have the ``load:`` expression type, which loads templates relative to
    this one: ``search_path`` (a path or a sequence of paths; with
    ``prepend_relative_search_path``, the default, the template's own directory comes first)
    and ``loader_class`` (``TemplateLoader``), which gets the same configuration keywords.
    """

    expression_types: ClassVar[dict[str, Any]] = {
        **PageTemplate.expression_types,
        'load': partial(ProxyExpr, '__loader', ignore_prefix=False),
    }

    prepend_relative_search_path = True

    # The relative template loader: `loader_class(...).bind(type(self))`, set by `__init__`.
    _loader: Callable[[str], Any]

    def __init__(
        self,
        filename: str | os.PathLike[str],
        loader_class: type[TemplateLoader] = TemplateLoader,
        package_name: Optional[str] = None,
        search_path: Optional[Iterable[str | os.PathLike[str]] | str | os.PathLike[str]] = None,
        **config: Any,
    ) -> None:
        paths = search_paths(search_path)

        # For `render_partial`: partials are looked for on this search path (and siblings are
        # built with these settings), before this template's own folder.
        self._partial_paths = list(paths)
        self._partial_config = dict(config)

        def post_init() -> None:
            # If the flag is set (this is the default), prepend the path relative to the
            # template file to the search path
            if self.prepend_relative_search_path:
                path: Any
                if isinstance(self.filename, pathlib.PurePath) and not isinstance(self.filename, str):
                    path = self.filename.parent
                else:
                    path = os.path.dirname(self.filename)
                    if package_name is not None:
                        path = f'{package_name}:{path}'
                paths.insert(0, path)

            loader = loader_class(search_path=paths, **config)

            # Bind relative template loader instance to the same template class, providing
            # the same keyword arguments.
            self._loader = loader.bind(type(self))

        super().__init__(
            filename,
            package_name=package_name,
            post_init_hook=post_init,
            **config,
        )

    def _builtins(self) -> dict[str, Any]:
        d = super()._builtins()
        d['__loader'] = self._loader
        return d


class PageTextTemplate(PageTemplate):
    """Text-based template class: only ``${...}`` interpolation, no markup, nothing escaped.

    Takes a non-XML input::

      template = PageTextTemplate("Hello, ${name}.")
    """

    mode = 'text'


class PageTextTemplateFile(PageTemplateFile):
    """File-based text template whose ``render()`` returns ``bytes``, as Chameleon's does.

    They are encoded with the template's ``encoding``, UTF-8 by default.
    """

    mode = 'text'

    # `bytes` where the base class returns `str`, as Chameleon's PageTextTemplateFile does.
    def render(self, encoding: Optional[str] = None, **kw: Any) -> bytes:  # ty: ignore[invalid-method-override]
        result = super().render(encoding, **kw)
        return result.encode(self.encoding or 'utf-8')

    # `bytes`, as `render`.
    async def render_async(  # ty: ignore[invalid-method-override]
        self, encoding: Optional[str] = None, *, offload: bool = False, **kw: Any
    ) -> bytes:
        if type(self).render is not PageTextTemplateFile.render:
            return await render_overridden(self, encoding, kw, offload)  # type: ignore[no-any-return]
        result = await super().render_async(encoding, offload=offload, **kw)
        return result.encode(self.encoding or 'utf-8')


# The `render` methods `render_async` stands in for; a subclass's own is called instead.
BASE_RENDERS = (PageTemplate.render, PageTextTemplateFile.render)


__all__ = [
    'BOOLEAN_HTML_ATTRIBUTES',
    'HTML5_BOOLEAN_ATTRIBUTES',
    'BaseTemplate',
    'BaseTemplateFile',
    'Macro',
    'Macros',
    'PageTemplate',
    'PageTemplateFile',
    'PageTextTemplate',
    'PageTextTemplateFile',
]
