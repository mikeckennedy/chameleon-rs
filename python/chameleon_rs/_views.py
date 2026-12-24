# Parts ported from chameleon-flask (https://github.com/mikeckennedy/chameleon-flask at 326644f:
# chameleon_flask/engine.py) and fastapi-chameleon (https://github.com/mikeckennedy/fastapi-chameleon
# at 4d070f2: fastapi_chameleon/engine.py), modified: one core shared by the framework modules,
# rendering async views with `render_async`, and the decorator-order check.
"""The framework integrations' shared core (private).

``Integration`` holds everything a ``@template`` view does that does not depend on the
framework, and each framework module subclasses it with what does: its response objects, where
its settings live, what it adds to a view's model, how to list an app's routes and how to run a
check when the app starts. This module must not import a framework.
"""

from __future__ import annotations

import inspect
import os
import stat
import sys
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping
from functools import wraps
from typing import Any, Optional

from chameleon_rs import _settings
from chameleon_rs._files import (
    OWN_FOLDERS,
    FileId,
    configured_folders,
    in_any,
    is_package,
    one_spelling,
    remembered_spelling,
    stat_identity,
    too_long,
)
from chameleon_rs.config import STRICT_NAMES
from chameleon_rs.loader import INSIDE, import_package_resource, not_found, search_paths
from chameleon_rs.template import render_async_with
from chameleon_rs.web import DecoratorOrderError, ErrorPage, TemplateError, model_of
from chameleon_rs.zpt.loader import TemplateLoader


class Integration:
    """A framework's part of the integration; the framework module subclasses it once."""

    # The settings slot (`_settings.VIEW_SLOTS`) and the module whose `template_path` global
    # keeps the original library's module state.
    name: str = ''
    module: str = ''
    # The integration's base exception (`FlaskChameleonException`, ...): its messages are the
    # original library's.
    error: type[TemplateError] = TemplateError
    # The response type, as the "expected a dict or ... as the return value" message names it.
    response_name: str = ''
    # The route decorators, as the decorator-order message names them.
    route_decorators: str = ''

    def settings(self) -> Optional[_settings.Settings]:
        """The configuration for the current render (the process-wide one by default)."""
        return _settings.views[self.name]

    def is_response(self, value: Any) -> bool:
        """Whether a view returned a response of its own (passed through unchanged)."""
        raise NotImplementedError

    def make_response(self, html: str, content_type: str, status_code: int) -> Any:
        """The framework's response for a rendered page."""
        raise NotImplementedError

    def view_context(self, args: tuple[Any, ...]) -> Optional[Mapping[str, Any]]:
        """Template variables the framework adds to a view's model, from the view's arguments
        (Starlette: ``request`` and ``url_for``); the model's own keys win. ``None``: none."""
        return None

    def routes(self, app: Any) -> Iterable[tuple[Any, str]]:
        """Every view the app's routes call, with a description of the route (``GET /path``),
        sub-routers, blueprints and mounted apps included."""
        raise NotImplementedError

    def watch(self, app: Any, check: Callable[[], None]) -> None:
        """Arranges for ``check`` to run when the app starts, before it handles a request."""
        raise NotImplementedError

    # --- Settings ---------------------------------------------------------------------------

    def configure(
        self,
        template_folder: Any,
        *,
        auto_reload: Optional[bool],
        restricted_namespace: Optional[bool],
        builtins: Optional[Mapping[str, Any]],
        app: Any,
        check_order: bool,
    ) -> None:
        """The framework modules' ``configure()``: this integration's slot and the partials'.
        With only ``app`` given, the settings are left as they are."""
        if app is not None:
            self.check_app(app)
        given = (template_folder, auto_reload, restricted_namespace, builtins)
        if app is None or any(setting is not None for setting in given):
            _settings.configure_view(
                self.name,
                template_folder,
                auto_reload=auto_reload,
                restricted_namespace=restricted_namespace,
                builtins=builtins,
                error=self.error,
            )
        if app is not None and check_order:
            self.watch_app(app)

    def global_init(
        self,
        template_folder: str,
        auto_reload: bool,
        cache_init: bool,
        restricted_namespace: bool,
        *,
        app: Any,
        check_order: bool,
    ) -> None:
        """The original libraries' setup call: this integration's slot only, a second call
        ignored with ``cache_init`` (but for ``app``, which is watched all the same)."""
        if app is not None:
            self.check_app(app)
        with _settings.lock:
            current = _settings.views[self.name]
            if current is None or not cache_init:
                base = current or _settings.first_configured()
                settings = _settings.setup_call_settings(
                    template_folder, auto_reload, restricted_namespace, base, self.error
                )
                _settings.install(views_settings={self.name: settings})
        if app is not None and check_order:
            self.watch_app(app)

    def clear(self) -> None:
        _settings.install(views_settings={self.name: None})

    def template_path(self) -> Optional[str]:
        """The legacy module global (``None`` when not configured)."""
        current = _settings.views[self.name]
        return None if current is None else current.template_folder

    # --- Rendering --------------------------------------------------------------------------

    def page(self, template_file: str) -> Any:
        settings = self.settings()
        if settings is None:
            msg = 'You must call global_init() before rendering templates.'
            raise self.error(msg)
        loader = settings.loader
        # The hot path: a name seen before costs no `stat`. Only names that passed the
        # `strict_names` check are remembered, and each loader belongs to one `Settings`, so a
        # hit needs no check either.
        names = loader.__dict__.get('_rs_names')
        # A loader that reloads looks again (`spelling` checks a remembered spelling still
        # names the file): the one stat its template's own reload check makes anyway.
        if names is not None and type(template_file) is str and not settings.auto_reload:
            spec = names.get(template_file)
            if spec is not None:
                return loader[spec]
        if settings.strict_names and isinstance(template_file, str):
            # The loader checks too, but by then `view_spelling` would remember the name.
            spec, folder = template_file.strip(), settings.template_folder
            if too_long(spec):
                raise not_found(spec)
            path = os.path.normpath(os.path.join(folder, spec))
            if is_package(spec) or not in_any(path, [folder, *configured_folders(None)]):
                raise not_found(spec, outside=True)
        return loader[view_spelling(loader, template_file, settings.strict_names)]

    def render(self, template_file: str, template_data: Mapping[str, Any]) -> str:
        return self.page(template_file).render(encoding='utf-8', **template_data)  # type: ignore[no-any-return]

    async def render_async(self, template_file: str, template_data: Mapping[str, Any]) -> str:
        # The model as a dict, not keywords: a variable named `offload` is the template's, not
        # `PageTemplate.render_async`'s own argument.
        page = self.page(template_file)
        return await render_async_with(page, 'utf-8', dict(template_data), page.concurrent, False)  # type: ignore[no-any-return]

    def model(self, value: Any, extra: Optional[Mapping[str, Any]] = None) -> Mapping[str, Any]:
        model = model_of(value)
        if model is None:
            msg = f'Invalid return type {type(value)}, we expected a dict or {self.response_name} as the return value.'
            raise self.error(msg)
        if extra:
            return {**extra, **model}
        return model

    def render_response(
        self,
        template_file: str,
        value: Any,
        content_type: str,
        status_code: int,
        extra: Optional[Mapping[str, Any]] = None,
    ) -> Any:
        if self.is_response(value):
            return value
        html = self.render(template_file, self.model(value, extra))
        return self.make_response(html, content_type, status_code)

    async def render_response_async(
        self,
        template_file: str,
        value: Any,
        content_type: str,
        status_code: int,
        concurrent: Optional[bool] = None,
        offload: bool = False,
        extra: Optional[Mapping[str, Any]] = None,
    ) -> Any:
        if self.is_response(value):
            return value
        model = dict(self.model(value, extra))
        page = self.page(template_file)
        if concurrent is None:
            concurrent = page.concurrent
        html = await render_async_with(page, 'utf-8', model, bool(concurrent), offload)
        return self.make_response(html, content_type, status_code)

    def error_response(self, page: ErrorPage, extra: Optional[Mapping[str, Any]] = None) -> Any:
        # Always text/html, whatever the view's own content type, as in the original libraries.
        html = self.render(page.template_file, error_model(page, extra))
        return self.make_response(html, 'text/html', page.status_code)

    async def error_response_async(self, page: ErrorPage, extra: Optional[Mapping[str, Any]] = None) -> Any:
        html = await self.render_async(page.template_file, error_model(page, extra))
        return self.make_response(html, 'text/html', page.status_code)

    # --- The decorator ----------------------------------------------------------------------

    def view_template(self, f: Callable[..., Any], template_file: Optional[str]) -> str:
        """The template a view renders: ``template_file``, or for a bare ``@template`` the one
        named after the view (``bare_template``, looked for once, when the view is decorated)."""
        # The original libraries set their `template_path` global to the default here too.
        state = vars(sys.modules[self.module])
        if not state.get('template_path'):
            state['template_path'] = 'templates'
        if isinstance(template_file, str) and template_file:
            return template_file
        return bare_template(f, state['template_path'])

    def decorate(
        self,
        f: Callable[..., Any],
        template_file: Optional[str],
        content_type: str,
        status_code: int,
        concurrent: Optional[bool] = None,
        offload: bool = False,
    ) -> Callable[..., Any]:
        """Wraps a view (sync or async) to render its template with what it returns."""
        view_template = self.view_template(f, template_file)

        @wraps(f)
        def sync_view_method(*args: Any, **kwargs: Any) -> Any:
            try:
                value = f(*args, **kwargs)
                return self.render_response(view_template, value, content_type, status_code, self.view_context(args))
            except ErrorPage as page:
                return self.error_response(page, self.view_context(args))

        @wraps(f)
        async def async_view_method(*args: Any, **kwargs: Any) -> Any:
            try:
                value = await f(*args, **kwargs)
                return await self.render_response_async(
                    view_template, value, content_type, status_code, concurrent, offload, self.view_context(args)
                )
            except ErrorPage as page:
                return await self.error_response_async(page, self.view_context(args))

        wrapper = async_view_method if inspect.iscoroutinefunction(f) else sync_view_method
        remember_view(f, wrapper)
        return wrapper

    # --- The decorator-order check ----------------------------------------------------------

    def check_views(self, app: Any, ignore: Iterable[Any] = ()) -> None:
        """Raises ``DecoratorOrderError`` naming each view of ``app`` that a route registered
        before ``@template`` wrapped it. ``ignore``: views not to flag (the function a route
        calls, or its ``@template`` wrapper)."""
        problems = misordered(self.routes(app), ignore)
        if not problems:
            return
        lines = [
            f'@template must be placed below the route decorator ({self.route_decorators}) on '
            f'{describe_view(view)} (route {where}): the route was registered with the undecorated view, '
            'so its template never renders. Put the route decorator first (outermost) and @template under it.'
            for view, where in problems
        ]
        raise DecoratorOrderError('\n'.join(lines))

    def check_app(self, app: Any) -> None:
        """Raises ``TypeError`` unless ``app`` is an application this integration can watch."""
        raise NotImplementedError

    def watch_app(self, app: Any) -> None:
        """Runs ``check_views(app)`` when the app starts (once per app, however often this is
        called; once the check passed, it does nothing)."""
        self.check_app(app)
        if app in watched_apps:
            return
        watched_apps[app] = True
        app_ref = weakref.ref(app)
        passed = False

        def check() -> None:
            nonlocal passed
            if passed:
                return
            current = app_ref()
            if current is not None:
                self.check_views(current)
            passed = True

        self.watch(app, check)


def bare_template(view: Callable[..., Any], folder: str) -> str:
    """The template of a view under a bare ``@template``: ``{last module name}/{function
    name}.html``, or ``.pt`` when ``folder`` has no such ``.html`` file."""
    module_name = view.__module__
    if '.' in module_name:
        module_name = module_name.split('.')[-1]
    view_name = view.__name__  # ty: ignore[unresolved-attribute] - views are functions
    name = f'{module_name}/{view_name}.html'
    if not os.path.exists(os.path.join(folder, name)):
        name = f'{module_name}/{view_name}.pt'
    return name


def folder_loader(
    search_path: Any,
    auto_reload: Optional[bool],
    restricted_namespace: Optional[bool],
    strict_names: Optional[bool],
) -> TemplateLoader:
    """A loader of the folder (or folders) ``search_path``, with the options that were given
    (``None``: the template classes' defaults, and ``CHAMELEON_STRICT_NAMES``)."""
    options: dict[str, Any] = {}
    folders = search_paths(search_path)
    # Not with a package's folder (`pkg:dir`), which has no path to stay in.
    if (STRICT_NAMES if strict_names is None else strict_names) and not any(map(is_package, folders)):
        options[INSIDE] = tuple(folders)
    if auto_reload is not None:
        options['auto_reload'] = auto_reload
    if restricted_namespace is not None:
        options['restricted_namespace'] = restricted_namespace
    OWN_FOLDERS[tuple(folder for folder in folders if not is_package(folder))] = None
    return TemplateLoader(search_path, **options)


def outside_folder(name: object) -> bool:
    """Whether a template name could load a file outside the template folder: empty, an absolute
    path, a ``..`` segment, a backslash, a drive letter or a package spec (``:``), a NUL. This
    refuses all that Jinja's ``FileSystemLoader`` does (its ``split_template_path``), and more.

    A name with surrounding whitespace is refused too: Chameleon's loader would strip it, where
    Jinja looks for that exact file.

    For the Jinja-shaped APIs (``starlette.Templates``, ``litestar.ChameleonEngine``,
    ``robyn.ChameleonTemplate``), which always check. The decorator APIs go by where the name
    ends up instead, unless ``strict_names`` is off."""
    spec = name if isinstance(name, str) else ''
    return (
        not spec
        or too_long(spec)
        or spec != spec.strip()
        or spec.startswith('/')
        or os.path.isabs(spec)
        or '\\' in spec
        or ':' in spec
        or '\0' in spec
        or any(piece == '..' for piece in spec.split('/'))
    )


def canonical(name: str) -> str:
    """``name`` without ``.`` and empty segments (``./a//b.pt`` is ``a/b.pt``), as Jinja's
    ``split_template_path`` drops them. Each spelling a request uses would otherwise compile and
    keep its own copy."""
    return '/'.join(piece for piece in name.split('/') if piece not in {'', '.'})


def spelling(loader: Any, name: str) -> Optional[str]:
    """The name to load ``name`` by, or ``None`` if no folder of ``loader`` has a regular file
    of that name (a directory is not a template). Every spelling of one file (``./a//b.pt``,
    and on a case-insensitive filesystem ``A.PT``) loads by the first one seen, so the loader's
    cache holds one template per file, however requests spell it.

    The file is found as the loader finds it: its ``default_extension`` added to a name without
    a dot, its folders in order, an absolute path as it is (``..`` segments are kept: the
    filesystem resolves them). The caller must leave a package spec (``pkg:path``) to the
    loader."""
    if not os.path.isabs(name):
        name = canonical(name)
    identity = loader_identity(loader, name)
    if identity is None:
        return None
    if identity is PACKAGED:
        return name
    return remembered_spelling(loader, identity, name, lambda first: loader_identity(loader, first))


# `loader_identity` of a name a package folder of the search path has: loaded as it is spelled.
PACKAGED: Any = object()


def loader_identity(loader: Any, name: str) -> Optional[FileId]:
    """The file ``loader`` would load for ``name`` (device and inode), or ``None`` if it finds
    no regular file (``spelling``'s search)."""
    absolute = os.path.isabs(name)
    extension = getattr(loader, 'default_extension', None)
    filename = name + extension if extension is not None and '.' not in name else name
    for folder in [''] if absolute else loader.search_path:
        if folder and not os.path.isabs(folder) and ':' in folder:
            # A package's folder (`pkg:dir`), which the loader tries in this order: if it has
            # the name, that is what loads.
            found = find_in_package(folder, filename)
            if found is MISSING:
                continue
            return found  # type: ignore[no-any-return]
        path = os.path.join(folder, filename) if folder else filename
        try:
            info = os.stat(path)
        except (OSError, ValueError):
            continue
        return stat_identity(path, info) if stat.S_ISREG(info.st_mode) else None
    return None


MISSING: Any = object()


def find_in_package(folder: str, filename: str) -> Any:
    """What the package folder ``folder`` (``pkg:dir``) has for ``filename``, found as
    ``TemplateLoader.load`` finds it: ``MISSING`` if nothing, ``None`` for a directory (not a
    template), else the file's identity. A resource without a file (in a zip, whose names are
    case-sensitive) is ``PACKAGED``: loaded as it is spelled."""
    package, path = folder.split(':', 1)
    try:
        with import_package_resource(package) as files:
            resource = files.joinpath(path).joinpath(filename)
            if not resource.exists():  # ty: ignore[unresolved-attribute]
                return MISSING
            if not resource.is_file():
                return None
            if isinstance(resource, os.PathLike):
                found = os.fspath(resource)
                return stat_identity(found, os.stat(found))
            return PACKAGED
    except Exception:  # noqa: BLE001 - the loader's own lookup raises it, when it loads
        return MISSING


# How many names a loader remembers before it starts over: names built from request data must
# not grow its caches without bound.
NAMES_LIMIT = 1024


def known_spelling(loader: Any, name: str) -> Optional[str]:
    """``spelling``, remembered per name (``_rs_known`` on ``loader``, bounded by
    ``NAMES_LIMIT``), so a name seen before costs no ``stat``. A loader that reloads checks
    every time: two names of one file (a hard link) part once a deployment replaces that file.
    Missing files aren't remembered."""
    if may_reload(loader):
        return spelling(loader, name)
    names = loader.__dict__.setdefault('_rs_known', {})
    found = names.get(name)
    if found is None:
        found = spelling(loader, name)
        if found is not None:
            if len(names) >= NAMES_LIMIT:
                names.clear()
            names[name] = found
    return found  # type: ignore[no-any-return]


def may_reload(loader: Any) -> bool:
    """Whether ``loader``'s templates may reload: its ``auto_reload`` option, else the defaults
    of the template classes it loads with (``formats``: a subclass may set its own). A loader
    that shows neither counts as reloading."""
    kwargs = getattr(loader, 'kwargs', None)
    formats = getattr(loader, 'formats', None)
    if not isinstance(kwargs, dict) or not isinstance(formats, dict) or not formats:
        return True
    value = kwargs.get('auto_reload')
    if value is not None:
        return bool(value)
    return any(getattr(cls, 'auto_reload', True) for cls in formats.values())


def view_spelling(loader: Any, name: Any, normalize: bool) -> Any:
    """The name ``Integration.page`` loads ``name`` by: its file's one spelling (``spelling``).
    Anything that is not a regular file found that way (a missing file, a package spec, a
    directory, not a string) is returned as given, for the loader to resolve or refuse. Only
    names that reached a file are remembered (``_rs_names`` on the loader, bounded by
    ``NAMES_LIMIT``). ``normalize``: a ``..`` after a symlink is the path's, as in a loader with
    ``strict_names``, not the filesystem's."""
    if not isinstance(name, str):
        return name
    # The loader strips its spec too.
    spec = name.strip()
    if not spec or '\0' in spec or (':' in spec and not os.path.isabs(spec)):
        return name
    found = spelling(loader, one_spelling(spec) if normalize else spec)
    if found is None:
        return name
    if too_long(name):
        return found
    names = loader.__dict__.setdefault('_rs_names', {})
    if len(names) >= NAMES_LIMIT:
        names.clear()
    names[name] = found
    return found


def is_not_found(exc: ValueError) -> bool:
    """Whether ``exc`` is the loader's "no such template" (``chameleon_rs.loader``'s
    ``Template not found: {spec}.``), not an error from compiling the template."""
    return type(exc) is ValueError and str(exc).startswith('Template not found: ')


def error_model(page: ErrorPage, extra: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    data = page.template_data or {}
    return {**extra, **data} if extra else data


# --- Views wrapped by @template, for the decorator-order check ------------------------------

# Every function @template wrapped, with the functions it wraps in turn (`__wrapped__`), and
# the wrappers @template made. Weak: views defined in tests come and go. Membership is by
# equality, so a bound method (a new object each time `obj.method` is read) matches.
# Callables that cannot be weakly referenced (instances of classes without `__weakref__`) are
# kept by identity in `strong_originals`.
originals: weakref.WeakSet[Any] = weakref.WeakSet()
wrappers: weakref.WeakSet[Any] = weakref.WeakSet()
strong_originals: dict[int, Any] = {}
# The apps whose start is watched (`watch_app`), so watching twice does nothing.
watched_apps: weakref.WeakKeyDictionary[Any, bool] = weakref.WeakKeyDictionary()


def wrapped_chain(f: Any) -> Iterator[Any]:
    """``f`` and what it wraps (``__wrapped__``), in order."""
    seen: set[int] = set()
    while f is not None and id(f) not in seen and len(seen) < 100:
        seen.add(id(f))
        yield f
        f = getattr(f, '__wrapped__', None)


def view_identity(f: Any) -> Any:
    """What identifies a view: a bound method by its function and instance, anything else by
    identity."""
    func = getattr(f, '__func__', None)
    owner = getattr(f, '__self__', None)
    if func is not None and owner is not None:
        return ('method', id(func), id(owner))
    return id(f)


def remember_view(f: Any, wrapper: Any) -> None:
    for g in wrapped_chain(f):
        try:
            originals.add(g)
        except TypeError:
            strong_originals[id(g)] = g
    wrappers.add(wrapper)


def is_original(f: Any) -> bool:
    if strong_originals.get(id(f)) is f:
        return True
    try:
        return f in originals
    except TypeError:
        return False


def is_wrapper(f: Any) -> bool:
    try:
        return f in wrappers
    except TypeError:
        return False


def misordered(routes: Iterable[tuple[Any, str]], ignore: Iterable[Any] = ()) -> list[tuple[Any, str]]:
    """The routes whose view is a function ``@template`` wrapped after the route registered it,
    so the route calls the function itself. Not flagged: a function whose wrapper another route
    of the app calls (it is registered raw on purpose), and the views in ``ignore`` (or wrapped
    by a wrapper in it)."""
    routes = list(routes)
    covered: set[Any] = set()
    for view in ignore:
        covered.update(view_identity(h) for h in wrapped_chain(view))
    for endpoint, _where in routes:
        for g in wrapped_chain(endpoint):
            if is_wrapper(g):
                covered.update(view_identity(h) for h in wrapped_chain(getattr(g, '__wrapped__', None)))
                break
    problems = []
    for endpoint, where in routes:
        for g in wrapped_chain(endpoint):
            if is_wrapper(g):
                break
            if is_original(g) and view_identity(g) not in covered:
                problems.append((g, where))
                break
    return problems


def describe_view(view: Any) -> str:
    """A view and where it is defined, for an error message: ``detail() at file:line``."""
    name = getattr(view, '__qualname__', None) or getattr(view, '__name__', None) or repr(view)
    code = getattr(view, '__code__', None)
    if code is None:
        return f'{name}()'
    return f'{name}() at {code.co_filename}:{code.co_firstlineno}'
