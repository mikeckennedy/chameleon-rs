# Ported from chameleon_partials (https://github.com/mikeckennedy/chameleon_partials,
# chameleon_partials/__init__.py at a3a95fd: `register_extensions`, `HTML`, `render_partial`,
# `extend_model`, `PartialsException`), modified: built into chameleon-rs, `render_partial`
# is in every template without being passed in the model and renders as a native frame of the
# caller's render; paths not in the registered folder also resolve against the calling
# template's folders (unless `partial_search='registered'`).
"""Built-in partials: ``render_partial(path, **kwargs)`` in any template renders another
template file with ``kwargs`` as its model, straight into the page.

A path is looked for in these places, in order:

1. The registered folder: the one given to ``chameleon_rs.configure(template_folder=...)`` (or
   to the alias ``register_extensions``), as chameleon_partials does.
2. The calling template's search path (the folders of the ``PageTemplateLoader`` that loaded it).
3. The calling template's own folder and each folder above it, up to the outermost of these that
   holds it: a configured folder (partials' or a framework integration's), a search path entry,
   and the nearest folder named ``templates`` in a Python package, as a Pyramid app has. With
   none of them, its own folder only.

These searches never leave the folder searched: a ``..`` or absolute path out of it is not
found. Nor, in the registered folder, is a package spec (``pkg:path``), as chameleon_partials
refuses from 0.2.1. A path found nowhere raises ``ValueError('Template not found: <path>.')``.
Resolutions are cached until the configuration changes.

With ``chameleon_rs.configure(partial_search='registered')`` only the registered folder is
searched, exactly as chameleon_partials (and with no folder registered a call raises
``PartialsException``): the default differs only where chameleon_partials raises. A renderer
with no template (the global ``chameleon_rs.render_partial``) always uses the registered folder
only.

The partial sees only its keyword arguments and ``render_partial`` (chameleon_partials'
semantics), and is rendered as with ``encoding='utf-8'``. Called from Python,
``render_partial(path, **kwargs)`` returns an ``HTML`` object (its ``__html__`` gives the
markup, so a template inserts it unescaped).

This module is also chameleon_partials' API: with ``chameleon_rs.compat.install()``,
``import chameleon_partials`` gives this module, and ``register_extensions``,
``extend_model``, ``render_partial``, ``HTML`` and ``PartialsException`` keep working. A
``chameleon_partials.render_partial`` from the original package, passed in a model, also
renders natively.
"""

from __future__ import annotations

import os
import types
import weakref
from typing import Any, Optional

from chameleon_rs import _native, _settings
from chameleon_rs._files import (
    CACHE_LIMIT,
    FileId,
    file_id,
    in_folder,
    is_inside,
    one_spelling,
    remembered_spelling,
    search_folders,
    shown,
    too_long,
)
from chameleon_rs.loader import INSIDE
from chameleon_rs.web import TemplateError

__all__ = [
    'HTML',
    'PartialsException',
    'clear',
    'extend_model',
    'register_extensions',
    'render_partial',
]

# chameleon_partials' module state: true once a template folder is configured. Code written
# for chameleon_partials resets it by hand, so it is read on every call.
has_registered_extensions: bool = False
template_path: Optional[str] = None


class PartialsException(TemplateError):
    """Raised when partials are configured or used incorrectly: registering a folder that does
    not exist, or rendering a partial from Python before any folder is configured. Errors from
    the templates themselves (``ValueError`` for a missing file) propagate unchanged."""


class HTML:
    """Rendered markup, as ``render_partial`` returns it from Python: ``__html__`` gives the
    text (``html_text``), so a template inserts it without escaping."""

    __slots__ = ('html_text',)

    def __init__(self, html_text: str) -> None:
        self.html_text: str = html_text

    def __html__(self) -> str:
        return self.html_text


class PartialRenderer:
    """Renders a partial template by path and returns an ``HTML`` object.

    Used for ``chameleon_rs.render_partial`` (no calling template) and a template's own
    ``render_partial`` builtin (the calling template for ``partial_search='caller'``).
    Written as a whole ``${render_partial(...)}`` expression it is not called at all: the
    partial renders as a native frame.
    """

    __slots__ = ('__weakref__', '_template')

    def __init__(self, template: Any = None) -> None:
        self._template = None if template is None else weakref.ref(template)

    @property
    def __name__(self) -> str:  # type: ignore[override]
        # As chameleon_partials' function is named (render errors show it).
        return 'render_partial'

    @property
    def template(self) -> Any:
        """The template this ``render_partial`` resolves relative to (``None``: none)."""
        return None if self._template is None else self._template()

    def __call__(self, template_file: str, **template_data: Any) -> HTML:
        # Called as Python inside a render that has a request (`chameleon_rs.kitewing`): the
        # partial sees it as `req`, as a native partial frame does, and so do its own partials.
        req = _native.current_request()
        if req is not None and 'req' in template_data:
            raise TypeError(
                'render_partial() got req=: every partial of this render already sees the request as `req`; '
                'pass the value under another name'
            )
        template = resolve(self.template, template_file)
        if 'render_partial' not in template_data:
            template_data['render_partial'] = getattr(template, '_partial_renderer', self)
        if req is not None and prepare(template) is not None:
            # Synchronous: a Python call can't await, so an awaitable value is refused.
            return HTML(_native.render_view(template, template_data, req, refuse_awaitables=True))
        return HTML(template.render(encoding='utf-8', **template_data))

    def __deepcopy__(self, memo: dict[int, Any]) -> PartialRenderer:
        # Copied with its template, the copy's; otherwise itself, as a function is.
        template = memo.get(id(self.template))
        return self if template is None else PartialRenderer(template)

    def __repr__(self) -> str:
        template = self.template
        return '<render_partial>' if template is None else f'<render_partial of {template!r}>'


# A render error lists its arguments as `<{type name} {__name__!r} at ...>`: chameleon_partials'
# `render_partial` is a function, so the type is named as functions are (as `_native` names
# `Scope`); `__qualname__` stays `PartialRenderer`.
# This is the class's own name; the `__name__` property is the instances'.
PartialRenderer.__name__ = 'function'  # ty: ignore[invalid-assignment]

render_partial = PartialRenderer()


def register_extensions(template_folder: str, auto_reload: bool = False, cache_init: bool = True) -> None:
    """chameleon_partials' setup call: configures the folder ``render_partial`` uses (only
    that; ``chameleon_rs.configure`` also configures the framework integrations). A second call
    is ignored unless ``cache_init`` is false. Raises ``PartialsException`` for a missing
    folder."""
    with _settings.lock:
        if has_registered_extensions and cache_init:
            return
        base = _settings.first_configured()
        settings = _settings.setup_call_settings(template_folder, auto_reload, True, base, PartialsException)
        _settings.install(partials_settings=settings)


def extend_model(model: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Adds ``render_partial`` to a view model (chameleon_partials' helper; not needed with the
    built-in, which every template has). Returns the model (a new dict for ``None``)."""
    if model is None:
        model = {}
    if not isinstance(model, dict):
        msg = 'The model must be a dictionary.'
        raise PartialsException(msg)
    model['render_partial'] = render_partial
    return model


def clear() -> None:
    """Forgets the folder partials use. ``chameleon_rs.clear()`` resets everything."""
    _settings.install(partials_settings=None)


def settings_changed(settings: Optional[_settings.Settings]) -> None:
    # Called by `_settings.install`.
    global has_registered_extensions, template_path
    has_registered_extensions = settings is not None
    template_path = None if settings is None else settings.template_folder


# --- Resolution -------------------------------------------------------------------------


def owner_of(caller: Any) -> Any:
    """The object whose settings ``caller``'s partials resolve against instead of the
    process-wide ones (a ``chameleon_rs.kitewing.Templates``, set on each template it loads as
    ``_rs_owner``), or ``None``. It has ``template_folder``, ``loader``, ``partial_search`` and
    ``shared(template)`` (one template per file)."""
    return getattr(caller, '__dict__', {}).get('_rs_owner')


def lookup_settings(caller: Any) -> tuple[Any, bool, Any]:
    """Where ``caller``'s partials are looked for: the registered folder's settings (``None``:
    none), whether the caller's folders are searched too, and the owner (``owner_of``)."""
    owner = owner_of(caller)
    if owner is not None:
        return owner, owner.partial_search == 'caller', owner
    settings = _settings.partials if has_registered_extensions else None
    return settings, caller is not None and _settings.search_mode == 'caller', None


def resolve(caller: Any, template_file: str) -> Any:
    """The template ``render_partial(template_file)`` names when called from ``caller`` (a
    template, or ``None`` from Python). Cached per caller and path until the configuration
    changes."""
    # `lookup_settings`, inline: this runs for each `render_partial` of each render.
    owner = None if caller is None else caller.__dict__.get('_rs_owner')
    if owner is None:
        registered = has_registered_extensions
        search = caller is not None and _settings.search_mode == 'caller'
    else:
        registered = True
        search = owner.partial_search == 'caller'
    if not registered and not search:
        msg = 'You must call register_extensions() before this function can be used.'
        raise PartialsException(msg)
    generation = (_settings.generation, registered, search)
    cache = None if caller is None else caller.__dict__.get('_partial_cache')
    if cache is None:
        cache = GLOBAL_CACHE if caller is None else caller.__dict__.setdefault('_partial_cache', {})
    key = one_spelling(template_file)
    hit = cache.get(key)
    if hit is not None and hit[0] == generation and (hit[2] is None or same_file(hit[1], *hit[2])):
        return hit[1]
    template, path = find_template(caller, template_file)
    if len(cache) >= CACHE_LIMIT:
        # Spellings that reach one file (`A.pt`, `a.PT` on a case-insensitive filesystem) share
        # its template, but each keeps an entry here, and names can come from requests.
        cache.clear()
    # A template that reloads is checked against the files on each hit (`same_file`).
    cache[key] = (generation, template, (path, file_id(path)) if getattr(template, 'auto_reload', False) else None)
    return template


def same_file(template: Any, path: str, identity: Optional[FileId]) -> bool:
    """Whether ``path`` (the file a name was found as) and ``template``'s own file are still the
    file ``identity`` they were. Once a deployment replaces one of two hard links, the name must
    not keep the other name's template, nor the template read the other file."""
    filename = getattr(template, 'filename', None)
    return (
        identity is not None
        and file_id(path) == identity
        # One `stat` when they are the same name, the usual case.
        and (not isinstance(filename, str) or filename == path or file_id(filename) == identity)
    )


GLOBAL_CACHE: dict[str, tuple[tuple[int, bool, bool], Any, Optional[tuple[str, Optional[FileId]]]]] = {}


def find_template(caller: Any, template_file: str) -> tuple[Any, str]:
    """The template for ``template_file``, and the path it was found as."""
    spec = template_file.strip()
    if too_long(spec):
        raise not_found(spec)
    name = one_spelling(spec)
    settings, search, owner = lookup_settings(caller)
    if settings is not None:
        try:
            if not in_folder(name, settings.template_folder):
                raise not_found(spec)
            identity = file_id(os.path.join(os.path.abspath(settings.template_folder), name))
            if identity is None:
                raise not_found(spec)
            folder = os.path.abspath(settings.template_folder)
            if owner is None and own_builtins(caller, settings):
                # A page with `builtins` of its own (a Flask app's `configure(app=...,
                # builtins=...)`, or a loader's `extra_builtins`): its partials get them too.
                path = os.path.join(folder, name)
                # But this folder's `strict_names`, whatever the page's.
                config = dict(getattr(caller, '_partial_config', {}))
                config.pop(INSIDE, None)
                if INSIDE in settings.loader.kwargs:
                    config[INSIDE] = (folder,)
                return sibling_template(caller, path, identity, config), path
            # One template per file, whatever the spelling: the first one seen loads it.
            first = remembered_spelling(settings.loader, identity, name, lambda f: file_id(os.path.join(folder, f)))
            return settings.loader.load(first), os.path.join(folder, name)
        except ValueError:
            if not search:
                raise
    for folder, root in search_folders(caller, settings, owner is not None):
        path = os.path.normpath(os.path.join(folder, name))
        # Never outside the root the folder belongs to: no `..` or absolute path out of it.
        if is_inside(path, root):
            identity = file_id(path)
            if identity is not None:
                sibling = sibling_template(caller, path, identity, getattr(caller, '_partial_config', {}))
                return (sibling if owner is None else owner.shared(sibling)), path
    raise not_found(spec)


def own_builtins(caller: Any, settings: _settings.Settings) -> bool:
    """Whether ``caller`` was given ``extra_builtins`` other than the registered folder's own
    ``builtins`` (``configure(builtins=...)``). False for a page the registered loader built, and
    for one whose ``extra_builtins`` is its class's (z3c.pt's)."""
    if caller is None:
        return False
    names = getattr(caller, '__dict__', {}).get('extra_builtins')
    # The names and their values, not the mapping: two configurations with the same names (the
    # views' and the partials' folders set apart) hold a copy each.
    return names is not None and (
        names.keys() != settings.builtins.keys() or any(names[k] is not v for k, v in settings.builtins.items())
    )


def not_found(spec: str) -> ValueError:
    # The loader's own error for a missing file.
    return ValueError(f'Template not found: {shown(spec)}.')


# Templates found on a caller's search path or folders (`partial_search='caller'`), shared by
# every caller that finds the same file with the same template class and (hashable) settings.
# Weak: a sibling lives as long as a caller's `_partial_cache` holds it. Its key holds plain
# settings by value and the class and other settings by `id` (`setting_key`), never the
# objects themselves: one that refers back to its caller would keep the caller, and so the
# sibling, alive for the life of the process. A sibling with an unhashable setting (a dict,
# which can change after it compiled) is not shared.
SIBLINGS: weakref.WeakValueDictionary[Any, Any] = weakref.WeakValueDictionary()

# Settings a sibling's key holds by value; any other is held by `id`.
PLAIN = (str, int, float, bool, bytes, type(None))
BY_ID = object()


def sibling_template(caller: Any, path: str, identity: FileId, config: dict[str, Any]) -> Any:
    cls = type(caller)
    paths = getattr(caller, '_partial_paths', [])
    try:
        # By the file, not the path's spelling: the first spelling seen builds the template.
        settings = tuple(sorted((k, setting_key(v)) for k, v in config.items()))
        key: Any = (identity, (BY_ID, id(cls)), tuple(setting_key(p) for p in paths), settings)
    except TypeError:
        # Unhashable settings or search path entries: not shared (the caller's own cache keeps
        # it).
        return cls(path, search_path=list(paths), **config)
    template = SIBLINGS.get(key)
    # One built by a hard link that has since been replaced (the file `identity` is gone from
    # its path) is not this file's any more.
    if template is not None and file_id(getattr(template, 'filename', path)) == identity:
        return template
    template = cls(path, search_path=list(paths), **config)
    try:
        # What the key holds by `id`, alive while the entry is (the class is the template's
        # own): no other object can take an `id` the key still has.
        template.__dict__['_rs_settings'] = (tuple(paths), tuple(config.values()))
        SIBLINGS[key] = template
    except (AttributeError, TypeError):
        # A template class without a `__dict__` or weak references: not shared.
        pass
    return template


def setting_key(value: Any) -> Any:
    if type(value) in PLAIN:
        return value
    if type(value) is tuple:
        return tuple(setting_key(v) for v in value)
    # Raises `TypeError` for an unhashable value, which `sibling_template` then doesn't share.
    hash(value)
    return (BY_ID, id(value))


# --- Native frames (called by the extension, once per call site or template per render) ---


def target_template(func: Any, template_file: Any) -> Any:
    """The template a native ``render_partial`` frame renders for ``func(template_file, ...)``,
    or ``None`` when ``func`` must be called as Python. A renderer resolves as calling it would
    (relative to its own template, not the caller: the global one, passed in a model, has none)."""
    if type(func) is PartialRenderer:
        return resolve(func.template, template_file)
    return legacy_target(func, template_file)


def legacy_target(func: Any, template_file: Any) -> Any:
    # chameleon_partials' own function (the original package, rendering through the compat
    # alias): its module state, read as the function itself reads it.
    if not isinstance(func, types.FunctionType) or func.__module__ != 'chameleon_partials':
        return None
    if func.__name__ != 'render_partial':
        return None
    module = func.__globals__
    if not module.get('has_registered_extensions'):
        return None
    loader = module.get('__templates')
    if loader is None:
        return None
    folder = module.get('template_path')
    if not isinstance(template_file, str) or not isinstance(folder, str):
        return None
    name_of = module.get('_template_name')
    if callable(name_of):
        # chameleon_partials 0.2.1 on: its own check and spelling (one template per file).
        name = name_of(template_file, folder)
    else:
        name = template_file if in_folder(template_file.strip(), folder) else None
    if name is None:
        # A name outside its folder or missing: called as Python, so the function decides (it
        # refuses one from 0.2.1 on), never loaded here around its check.
        return None
    return loader[name]


# The template classes `prepare` checks for, imported on first use.
page_template_class: Any = None
text_file_class: Any = None


def prepare(template: Any) -> Optional[tuple[Any, Any, Any]]:
    """What ``template.render(encoding='utf-8', ...)`` would use, in its order (defaults, then
    ``cook_check()``): ``(program, builtins, defaults)``, or ``None`` when the template cannot
    render as a native frame (another engine's, a text template, a ``_render`` function)."""
    global page_template_class, text_file_class
    if page_template_class is None:
        # `template` imports this module. An import statement here would look the module up in
        # `sys.modules` on every call, a dict every thread shares (a lock on free-threaded Python).
        from chameleon_rs.template import PageTemplate, PageTextTemplateFile

        # `page_template_class` last: another thread that sees it set uses both.
        text_file_class = PageTextTemplateFile
        page_template_class = PageTemplate
    PageTemplate, PageTextTemplateFile = page_template_class, text_file_class
    if not isinstance(template, PageTemplate) or isinstance(template, PageTextTemplateFile):
        return None
    defaults = template._encoded_defaults('utf-8', None)
    template.cook_check()
    if '_render' in template.__dict__ or type(template).render is not PageTemplate.render:
        return None
    program, builtins = template._compiled
    return program, builtins, defaults
