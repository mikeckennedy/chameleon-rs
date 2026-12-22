"""Process-wide settings for templates loaded by name: ``chameleon_rs.configure()``.

One call configures the template folder and its loader for everything that loads templates by
name: the built-in ``render_partial`` and the framework integrations (``chameleon_rs.flask``,
``chameleon_rs.starlette``, ``chameleon_rs.fastapi``, ``chameleon_rs.robyn``,
``chameleon_rs.litestar``). The old per-library calls
(``chameleon_partials.register_extensions``, ``chameleon_flask.global_init``,
``fastapi_chameleon.global_init``, ``chameleon_robyn.global_init``) are aliases of it, each
setting only its own slot. A configuration is an immutable ``Settings`` object swapped in
whole, so a render never sees half of one (free-threading).
"""

from __future__ import annotations

import keyword
import os
import re
import sys
import threading
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any, Literal, Optional, TypedDict

from chameleon_rs import _native
from chameleon_rs.web import TemplateError


class MarkdownExtensions(TypedDict, total=False):
    """The extensions of a ``markdown:`` profile (all on by default)."""

    table: bool
    strikethrough: bool
    tasklist: bool
    autolink: bool
    footnotes: bool


class MarkdownOptions(TypedDict, total=False):
    """The options of a ``markdown:`` profile, as ``configure(markdown={prefix: options})`` takes
    them (see the docs); a key left out keeps its default."""

    raw_html: Literal['escape', 'allow']
    images: bool
    inline: bool
    heading_ids: bool | str
    classes: Mapping[str, str]
    extensions: MarkdownExtensions
    max_length: Optional[int]


type MarkdownSetting = bool | Mapping[str, Literal[True] | MarkdownOptions]
"""``configure(markdown=...)``: ``True`` (``markdown:`` with the defaults), ``False`` (none) or
a mapping of profiles, prefix -> ``True`` (the defaults) or options."""


class Settings:
    """A configuration: the template folder, its loader, and the loader's options."""

    __slots__ = (
        'auto_reload',
        'builtins',
        'loader',
        'restricted_namespace',
        'strict_names',
        'strict_tags',
        'template_folder',
    )

    def __init__(
        self,
        template_folder: str,
        auto_reload: bool,
        restricted_namespace: bool,
        strict_tags: Optional[bool] = None,
        strict_names: Optional[bool] = None,
        builtins: Optional[Mapping[str, Any]] = None,
    ) -> None:
        from chameleon_rs.config import STRICT_NAMES, STRICT_TAGS
        from chameleon_rs.zpt.loader import TemplateLoader

        self.template_folder = template_folder
        self.auto_reload = auto_reload
        self.restricted_namespace = restricted_namespace
        self.strict_tags = STRICT_TAGS if strict_tags is None else strict_tags
        # Not a loader option: the integrations' `page()` checks names before the loader sees
        # them (`_views.outside_folder`), so it changes neither compiling nor the cache digest.
        self.strict_names = STRICT_NAMES if strict_names is None else strict_names
        kwargs: dict[str, Any] = {'auto_reload': auto_reload}
        if not restricted_namespace:
            kwargs['restricted_namespace'] = False
        if self.strict_tags:
            kwargs['strict_tags'] = True
        # Names every template loaded here can use, as Chameleon's `extra_builtins`: a copy, so
        # changing the caller's dict later changes nothing. A loader keyword only when there are
        # some, so templates otherwise keep their class's `extra_builtins` (z3c.pt's, say).
        names = dict(builtins or {})
        self.builtins: Mapping[str, Any] = MappingProxyType(names)
        if names:
            kwargs['extra_builtins'] = names
        self.loader = TemplateLoader(template_folder, **kwargs)

    def __repr__(self) -> str:
        # The opt-in settings only when on, so the default repr is what it was before them.
        extra = (
            (', strict_tags=True' if self.strict_tags else '')
            + (', strict_names=True' if self.strict_names else '')
            + (f', builtins={sorted(self.builtins)!r}' if self.builtins else '')
        )
        return (
            f'Settings(template_folder={self.template_folder!r}, auto_reload={self.auto_reload!r}, '
            f'restricted_namespace={self.restricted_namespace!r}{extra})'
        )


# The process-wide configuration, one slot per consumer, as the original libraries each had
# their own: `partials` (what `render_partial` resolves against; chameleon_partials'
# `register_extensions`) and one per framework integration in `views`, keyed by the names in
# `VIEW_SLOTS` (chameleon-flask's, fastapi-chameleon's and chameleon-robyn's `global_init`). `configure()` sets
# every slot, each alias only its own (`None`: not configured, or cleared). `views` is replaced
# whole, never mutated. `generation` is bumped by every change and keys the partial path caches.
VIEW_SLOTS = ('flask', 'starlette', 'fastapi', 'robyn', 'litestar')
partials: Optional[Settings] = None
views: dict[str, Optional[Settings]] = dict.fromkeys(VIEW_SLOTS)
generation = 0
# Held while a configuration is read, changed and stored, so two threads configuring at once (or
# one clearing) leave one's settings or the other's, never some of each. Renders don't take it.
lock = threading.RLock()
# Called after every change, keyed by module name (so a re-imported module replaces its own):
# the integrations keep their legacy `template_path` in step.
listeners: dict[str, Callable[[], None]] = {}

# Where `render_partial` looks: `'caller'` (the default, approved by Michael: the registered
# folder, then the calling template's search path, its folder and each folder above it up to
# the root of its template tree, never outside it (`partials._folders`); it only ever turns
# chameleon_partials' "not found" error into a render) or `'registered'`
# (chameleon_partials' own lookup: the registered folder only).
PARTIAL_SEARCH = ('caller', 'registered')
DEFAULT_SEARCH = 'caller'
search_mode = DEFAULT_SEARCH

# The `markdown:` expression types (Phase 11b): prefix -> native profile, built once by
# `configure(markdown=...)` and added to each template's expression types when it compiles
# (`chameleon_rs.tales.native_types`), unless the template class defines the prefix itself.
# Replaced whole, never mutated.
markdown_profiles: dict[str, _native.MarkdownProfile] = {}
DEFAULT_MARKDOWN_CACHE: int = _native.markdown_cache_limits()[0]
markdown_cache_size = DEFAULT_MARKDOWN_CACHE

# A prefix as Chameleon matches it (`tales.match_prefix`), and Chameleon's own prefixes, which a
# Markdown profile may not take.
_PREFIX = re.compile(r'[a-z][a-z0-9\-_]*')
_ID_PREFIX = re.compile(r'[A-Za-z0-9_-]*')
_RESERVED = frozenset({'python', 'string', 'not', 'exists', 'import', 'structure', 'load'})
_MARKDOWN_OPTIONS = frozenset({'raw_html', 'images', 'inline', 'heading_ids', 'classes', 'extensions', 'max_length'})
# A profile's default `max_length`, in characters: above a comment or a long page of
# documentation. Converting costs a few hundred bytes a character (`'>' * 1_000_000` peaks near
# 250 MB), so a million let a handful of posted texts at once cost gigabytes; 100,000 costs
# about 25 MB (130 MB at worst: thousands of references to one footnote). Trusted long text sets a larger limit, or None.
MARKDOWN_MAX_LENGTH = 100_000
_EXTENSIONS = ('table', 'strikethrough', 'tasklist', 'autolink', 'footnotes')


def _markdown_profile(name: object, options: Any) -> _native.MarkdownProfile:
    """One validated profile: ``options`` is ``True`` (the defaults) or a mapping of them."""
    if not isinstance(name, str) or not _PREFIX.fullmatch(name):
        msg = f'markdown: profile names are expression prefixes (lowercase, like "md-comment"), not {name!r}'
        raise ValueError(msg)
    if name in _RESERVED:
        msg = f"markdown: {name!r} is one of Chameleon's own expression types"
        raise ValueError(msg)
    if options is True:
        options = {}
    if not isinstance(options, Mapping):
        msg = f'markdown: the options for {name!r} must be a dict or True, not {options!r}'
        raise TypeError(msg)
    unknown = set(options) - _MARKDOWN_OPTIONS
    if unknown:
        msg = f'markdown: unknown option {min(unknown)!r} for {name!r} (one of {", ".join(sorted(_MARKDOWN_OPTIONS))})'
        raise ValueError(msg)

    def flag(key: str, default: bool) -> bool:
        value = options.get(key, default)
        if not isinstance(value, bool):
            msg = f'markdown: {key} for {name!r} must be True or False, not {value!r}'
            raise TypeError(msg)
        return value

    heading_ids = options.get('heading_ids', False)
    if heading_ids is True:
        heading_ids = ''
    elif heading_ids is False:
        heading_ids = None
    elif not isinstance(heading_ids, str):
        msg = f'markdown: heading_ids for {name!r} must be True, False or a prefix string, not {heading_ids!r}'
        raise TypeError(msg)
    elif not _ID_PREFIX.fullmatch(heading_ids):
        # comrak writes the prefix into `id` and `href` as it is.
        msg = f'markdown: heading_ids for {name!r} must be letters, digits, "-" and "_", not {heading_ids!r}'
        raise ValueError(msg)
    classes = options.get('classes', {})
    if not isinstance(classes, Mapping) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in classes.items()
    ):
        msg = f'markdown: classes for {name!r} must map element names to class strings, not {classes!r}'
        raise TypeError(msg)
    extensions = options.get('extensions', {})
    if not isinstance(extensions, Mapping):
        msg = f'markdown: extensions for {name!r} must be a dict, not {extensions!r}'
        raise TypeError(msg)
    if not set(extensions) <= set(_EXTENSIONS):
        msg = f'markdown: extensions for {name!r} must map some of {", ".join(_EXTENSIONS)} to True or False, not {extensions!r}'
        raise ValueError(msg)
    switches = {}
    for key in _EXTENSIONS:
        value = extensions.get(key, True)
        if not isinstance(value, bool):
            msg = f'markdown: extensions[{key!r}] for {name!r} must be True or False, not {value!r}'
            raise TypeError(msg)
        switches[key] = value
    max_length = options.get('max_length', MARKDOWN_MAX_LENGTH)
    if max_length is not None and (type(max_length) is not int or max_length < 0):
        msg = f'markdown: max_length for {name!r} must be a count of characters or None, not {max_length!r}'
        raise TypeError(msg)
    return _native.MarkdownProfile(
        name,
        raw_html=options.get('raw_html', 'escape'),
        images=flag('images', True),
        inline=flag('inline', False),
        heading_ids=heading_ids,
        classes=list(classes.items()),
        max_length=max_length,
        **switches,
    )


def markdown_settings(markdown: object) -> dict[str, _native.MarkdownProfile]:
    """``configure(markdown=...)``'s value as profiles: ``True`` is ``{'markdown': {}}``,
    ``False`` none, a mapping one profile per prefix."""
    if markdown is True:
        markdown = {'markdown': {}}
    elif markdown is False:
        markdown = {}
    if not isinstance(markdown, Mapping):
        msg = f'markdown must be True, False or a dict of profiles, not {markdown!r}'
        raise TypeError(msg)
    return {name: _markdown_profile(name, options) for name, options in markdown.items()}


# Names a `builtins` entry may not take: the template's own builtins, which macros, `template.*`
# and `nothing` rely on (`render_partial` may be replaced, as with `extra_builtins`), the
# compiler's internals, and chameleon-rs's internal names (`__loader`, `__rs_template`).
RESERVED_BUILTINS = frozenset({'template', 'macros', 'nothing', 'econtext', 'rcontext'})


def builtins_setting(builtins: object) -> dict[str, Any]:
    """``configure(builtins=...)``'s value, checked: a mapping of Python identifiers to values."""
    if not isinstance(builtins, Mapping):
        msg = f'builtins must be a dict of names to values, not {builtins!r}'
        raise TypeError(msg)
    checked = dict(builtins)
    for name in checked:
        if not isinstance(name, str):
            msg = f'builtins: names must be strings, not {name!r}'
            raise TypeError(msg)
        if not name.isidentifier() or keyword.iskeyword(name):
            msg = f'builtins: {name!r} is not a valid Python identifier'
            raise ValueError(msg)
        if name in RESERVED_BUILTINS or name.startswith('__'):
            msg = f'builtins: {name!r} is reserved for the template engine'
            raise ValueError(msg)
    return checked


def check_folder(template_folder: Optional[str | os.PathLike[str]], error: type[Exception] = TemplateError) -> None:
    """chameleon_partials' and chameleon-flask's checks, with their messages."""
    if not template_folder:
        msg = 'The template_folder must be specified.'
        raise error(msg)
    if not os.path.isdir(template_folder):
        msg = f"The specified template folder must be a folder, it's not: {template_folder}"
        raise error(msg)


def build(
    template_folder: Optional[str | os.PathLike[str]] = None,
    auto_reload: Optional[bool] = None,
    restricted_namespace: Optional[bool] = None,
    *,
    strict_tags: Optional[bool] = None,
    strict_names: Optional[bool] = None,
    builtins: Optional[Mapping[str, Any]] = None,
    base: Optional[Settings] = None,
    error: type[Exception] = TemplateError,
) -> Settings:
    """A configuration from ``base`` with the given settings changed (``None``: unchanged).
    ``builtins`` replaces the base's names whole (``{}``: none)."""
    if builtins is not None:
        # Before the folder: an invalid name changes nothing, whatever else is wrong.
        builtins = builtins_setting(builtins)
    folder = template_folder if template_folder is not None else (base.template_folder if base else None)
    check_folder(folder, error)
    if auto_reload is None:
        auto_reload = base.auto_reload if base else False
    if restricted_namespace is None:
        restricted_namespace = base.restricted_namespace if base else True
    if strict_tags is None and base:
        strict_tags = base.strict_tags
    if strict_names is None and base:
        strict_names = base.strict_names
    if builtins is None and base:
        builtins = base.builtins
    return Settings(str(folder), bool(auto_reload), bool(restricted_namespace), strict_tags, strict_names, builtins)


def changed(
    slots: Mapping[str, Optional[Settings]], base: Optional[Settings], template_folder: Any = None, **options: Any
) -> dict[str, Settings]:
    """New configurations for ``slots`` (name -> its current one), with the given settings changed
    (``build``'s). With a ``template_folder`` they all share one, started from ``base``. Without,
    each keeps its own folder and settings (one that has none starts from ``base``), and those
    that shared a configuration still do."""
    made: dict[int, Settings] = {}

    def new(current: Optional[Settings]) -> Settings:
        if id(current) not in made:
            made[id(current)] = build(template_folder, base=current, **options)
        return made[id(current)]

    if template_folder is not None:
        return {name: new(base) for name in slots}
    return {name: new(current or base) for name, current in slots.items()}


_KEEP: Any = object()


def first_configured() -> Optional[Settings]:
    """The configuration a ``configure()`` that leaves a setting out starts from: the partials'
    slot, else the first configured integration's."""
    if partials is not None:
        return partials
    return next((settings for settings in views.values() if settings is not None), None)


def install(
    *, partials_settings: Any = _KEEP, views_settings: Optional[Mapping[str, Optional[Settings]]] = None
) -> None:
    """Sets the slots given (``None`` clears one): ``views_settings`` maps integration slot names
    (``VIEW_SLOTS``) to their new configuration."""
    global partials, views, generation
    from chameleon_rs import partials as partials_module

    with lock:
        if partials_settings is not _KEEP:
            partials = partials_settings
        if views_settings:
            unknown = set(views_settings) - set(VIEW_SLOTS)
            if unknown:
                msg = f'unknown settings slot {min(unknown)!r}'
                raise ValueError(msg)
            views = {**views, **views_settings}
        generation += 1
        partials_module._configured(partials)
        for listener in list(listeners.values()):
            listener()


def configure_view(name: str, template_folder: Any = None, **options: Any) -> None:
    """An integration's ``configure()``: its own slot and the partials'."""
    with lock:
        own = views[name]
        new = changed({name: own, 'partials': partials}, own or partials, template_folder, **options)
        install(partials_settings=new['partials'], views_settings={name: new[name]})


def configure(
    template_folder: Optional[str | os.PathLike[str]] = None,
    *,
    auto_reload: Optional[bool] = None,
    restricted_namespace: Optional[bool] = None,
    strict_tags: Optional[bool] = None,
    strict_names: Optional[bool] = None,
    builtins: Optional[Mapping[str, Any]] = None,
    partial_search: Optional[str] = None,
    markdown: Optional[MarkdownSetting] = None,
    markdown_cache: Optional[int] = None,
) -> Optional[Settings]:
    """Configures chameleon-rs for the whole process (partials, framework integrations, and Markdown).

    Sets where templates loaded by name live for ``render_partial`` and the framework
    integrations (``chameleon_rs.flask``, ``chameleon_rs.starlette``,
    ``chameleon_rs.fastapi``, ``chameleon_rs.robyn``, ``chameleon_rs.litestar``), and how
    they load.

    ``template_folder``: an existing directory. ``auto_reload``: recompile a template when its
    file changes (checked at most once per file per render for partials). ``restricted_namespace``:
    ``False`` allows attributes such as Alpine.js's ``@click`` (chameleon-flask's option).
    ``strict_tags``: ``True`` makes an unclosed element carrying TAL, METAL or i18n attributes a
    ``ParseError`` at its start tag (default: ``CHAMELEON_STRICT_TAGS``, else off).
    ``strict_names``: ``True`` makes the integrations' decorator and module APIs (``@template``,
    ``render``, ``response``, ``ErrorPage.template_file``) refuse a template name that could
    reach outside the template folder (absolute, ``..``, a backslash, a drive letter or package
    spec, a NUL, surrounding whitespace) with the loader's ``ValueError('Template not found:
    ...')``, as for a missing file (default: ``CHAMELEON_STRICT_NAMES``, else off: they accept
    such names, as the original libraries do).
    ``builtins``: names every template loaded by name can use (pages and partials), as
    Chameleon's ``extra_builtins``: ``{'cache_id': build_cache_id}`` makes ``${cache_id(path)}``
    work without each view passing it. A model key of the same name wins. A new value replaces
    the old one whole (``{}`` removes them); templates compile again with it. Names must be
    Python identifiers, and not ``template``, ``macros``, ``nothing``, ``econtext``,
    ``rcontext`` or start with ``__``.
    ``partial_search``: ``'caller'`` (the default: partials are looked for in the template
    folder, then on the calling template's search path, then in its folder and each folder above
    it, never outside its template tree) or ``'registered'`` (chameleon_partials' lookup: the template folder only, a path not
    there being an error). ``markdown``: the ``markdown:`` expression types, ``True`` for
    ``markdown:`` with the defaults or a dict of profiles (prefix -> options, see the docs),
    ``False`` for none; it applies to templates compiled afterwards. ``markdown_cache``: how many
    conversions to keep (``0``: no cache). A setting left out keeps its current value (its own,
    in a module or for partials configured with another folder); the first call that sets the folder's settings must give the folder (``partial_search`` and the
    Markdown settings don't need one). Applies every time it is called (there is no
    ``cache_init``).

    Raises ``chameleon_rs.web.TemplateError`` for a missing folder, ``ValueError`` for an
    unknown ``partial_search``, an invalid Markdown setting or an invalid or reserved builtin
    name, ``TypeError`` for a Markdown or ``builtins`` setting of the wrong type (nothing
    changes then).
    """
    global search_mode, markdown_profiles, markdown_cache_size
    # Everything is checked before anything changes.
    if partial_search is not None and partial_search not in PARTIAL_SEARCH:
        msg = f'partial_search must be one of {PARTIAL_SEARCH}, not {partial_search!r}'
        raise ValueError(msg)
    if markdown_cache is not None:
        if isinstance(markdown_cache, bool) or not isinstance(markdown_cache, int):
            msg = f'markdown_cache must be a number of entries (0 or more), not {markdown_cache!r}'
            raise TypeError(msg)
        if not 0 <= markdown_cache <= sys.maxsize:
            msg = f'markdown_cache must be a number of entries (0 or more), not {markdown_cache!r}'
            raise ValueError(msg)
    profiles = markdown_settings(markdown) if markdown is not None else None
    if builtins is not None:
        builtins = builtins_setting(builtins)
    folder_given = (
        template_folder is not None
        or auto_reload is not None
        or restricted_namespace is not None
        or strict_tags is not None
        or strict_names is not None
        or builtins is not None
    )
    with lock:
        # A call without any argument too: the same settings, with new loaders.
        slots = None
        if folder_given or (partial_search is None and profiles is None and markdown_cache is None):
            slots = changed(
                {**views, 'partials': partials},
                first_configured(),
                template_folder,
                auto_reload=auto_reload,
                restricted_namespace=restricted_namespace,
                strict_tags=strict_tags,
                strict_names=strict_names,
                builtins=builtins,
            )
        if profiles is not None or markdown_cache is not None:
            size = markdown_cache_size if markdown_cache is None else markdown_cache
            # First, so a failure leaves the settings as they were. It also empties the cache:
            # conversions by an earlier configuration's profiles are dropped.
            _native.set_markdown_cache(size)
            markdown_cache_size = size
            if profiles is not None:
                markdown_profiles = profiles
        if partial_search is not None:
            search_mode = partial_search
        if slots is None:
            install()
        else:
            settings = slots.pop('partials')
            install(partials_settings=settings, views_settings=slots)
        return partials


def clear() -> None:
    """Forgets everything ``configure()`` set, in every framework module and for
    ``render_partial``: folders and their settings, ``partial_search`` and the Markdown
    settings, as when the process started. For tests, which can call it between two
    configurations. A configuration stored in one Flask or Quart app
    (``chameleon_rs.flask.configure(app=...)``) stays with that app."""
    global search_mode, markdown_profiles, markdown_cache_size
    with lock:
        search_mode = DEFAULT_SEARCH
        markdown_profiles = {}
        markdown_cache_size = DEFAULT_MARKDOWN_CACHE
        _native.set_markdown_cache(DEFAULT_MARKDOWN_CACHE)
        install(partials_settings=None, views_settings=dict.fromkeys(VIEW_SLOTS))
