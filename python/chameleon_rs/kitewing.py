"""chameleon-rs for Kitewing: ``Templates``, a ``kitewing.TemplateEngine`` (``template_api`` 1),
and ``template``, which builds Kitewing's ``TemplateMark``.

    import chameleon_rs.kitewing as chameleon
    from chameleon_rs.kitewing import template

    templates = chameleon.Templates(Path(__file__).parent / 'templates', markdown=True)
    app = App(templates=templates)

    @app.get('/episodes/{show_id}')
    @template('episodes/show.pt', gzipped=True)
    async def show(show_id: int) -> dict: ...

Built on chameleon-rs's own core, following Kitewing's protocol (not the other framework
modules). Every setting is the ``Templates`` object's own, fixed when it is made: its folder,
loader, ``render_partial`` lookup and Markdown profiles. ``chameleon_rs.configure()`` is neither
needed nor read, and the other framework modules keep their process-wide settings. (The native
Markdown conversion cache, ``configure(markdown_cache=...)``, stays process-wide.)

What Kitewing asks of an engine, and how this one does it:

- ``start(names, dev=...)`` compiles each name, then every template it names by a literal path
  (``render_partial('...')`` and ``load: ...``) and theirs, so a missing partial or layout stops
  the start, also one that a ``|`` fallback or a false condition would have covered. A repeat
  compiles nothing again; ``dev=True`` turns reloading on for good.
- ``render_page`` and ``render_page_async`` return UTF-8 ``bytes``, made from the render's
  buffer without building a ``str`` (lone surrogates: ``UnicodeEncodeError``).
- The request is the template variable ``req`` in the page, its macros and every partial it
  renders; ``render_partial(..., req=...)`` raises ``TypeError``, and a model key ``req`` raises
  ``ValueError``. A render started inside another without a request (``render('mail.pt')`` in a
  page's helper) has no ``req``. Three limits, all for ``render_partial`` called as Python and not
  written as ``${render_partial(...)}``: in a task or thread that a helper starts itself
  (``asyncio.gather``, ``asyncio.to_thread``) the partial has no ``req``; a synchronous render
  that switches greenlets (gevent) can see the other greenlet's request; and so can the
  ``finally`` block of a suspended helper whose render was abandoned (neither awaited to its end
  nor closed, which a server doesn't do) in a reference cycle, when Python's garbage collector
  runs it during another page's render. (Dropping such a render frees it at once, and its helpers'
  ``finally`` blocks see its own request. On free-threaded Python, when the last reference goes on
  another thread than the helper's, they may run later, and then see the request of whatever renders
  there.)
- The model is never written to (the render's scope is a copy of it) and nothing keeps it, nor
  the request, after the render. A render error is the exception: as Chameleon's, its formatted
  message keeps the render's variables (the request among them) as long as it is kept.
- The synchronous render (a ``def`` view) raises ``TypeError`` where the template uses an
  awaitable value, and leaves the value as it is (never closed: the app made it).
- Every name is escaped as HTML whatever its extension: every template loads with the page
  template class, never the text one.
- ``strict_names`` (on by default) keeps templates in the folder. A view's name with a ``..`` in
  it, an absolute path or a package spec is the loader's ``ValueError('Template not found: ...')``,
  and so is a ``load:`` path that ends up outside (``load: ../shared/layout.pt`` that stays inside is
  fine): in ``start`` for a literal one, in the render for one from the model. Only this object's
  folder counts, not another one's nor a process-wide one.

Imports ``kitewing`` (not imported by ``import chameleon_rs``).
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping
from typing import Any, ClassVar, Optional

from kitewing import TemplateMark  # ty: ignore[unresolved-import] - private until its launch, not in the dev venv

from chameleon_rs import _native, _settings
from chameleon_rs import loader as base_loader
from chameleon_rs._views import outside_folder, view_spelling
from chameleon_rs.loader import INSIDE
from chameleon_rs.template import PageTemplateFile

__all__ = ['Templates', 'template']


def template(
    name: str,
    *,
    status: Optional[int] = None,
    content_type: Optional[str] = None,
    gzipped: bool = False,
    htmx: Optional[str] = None,
    concurrent: Optional[bool] = None,
) -> TemplateMark:
    """Marks a view to render ``name`` with what it returns (Kitewing's ``TemplateMark``).

    ``status``, ``content_type``, ``gzipped`` and ``htmx`` are Kitewing's (see its docs).
    ``concurrent``: for an ``async def`` view, native partials called with an awaitable
    argument render concurrently (default: the ``Templates`` object's ``concurrent``).
    """
    options: dict[str, Any] = {}
    if concurrent is not None:
        if not isinstance(concurrent, bool):
            msg = f'concurrent must be True or False, not {concurrent!r}'
            raise TypeError(msg)
        options['concurrent'] = concurrent
    return TemplateMark(name, status=status, content_type=content_type, gzipped=gzipped, htmx=htmx, options=options)


class OwnedLoader(base_loader.TemplateLoader):
    """The loader of a ``Templates`` object's templates, and of their ``load:`` expressions: one
    template per file for the whole object (``Templates.shared``), so a layout used by many
    pages compiles once."""

    def load(self, spec: Any, cls: Any = None) -> Any:  # type: ignore[override]
        found = super().load(spec, KitewingTemplate if cls is None else cls)
        owner = self.kwargs.get('_rs_owner')
        return found if owner is None else owner.shared(found)

    __getitem__ = load


class KitewingTemplate(PageTemplateFile):
    """A page template loaded by a ``Templates`` object (its ``_rs_owner``): reloads while the
    object does, compiles with its Markdown profiles, and counts its compiles."""

    def __init__(self, filename: Any, loader_class: type[Any] = OwnedLoader, **config: Any) -> None:
        super().__init__(filename, loader_class=loader_class, **config)

    @property  # type: ignore[override]
    def auto_reload(self) -> bool:
        owner = self.__dict__.get('_rs_owner')
        return owner is not None and owner.reloading

    def _markdown_profiles(self) -> Optional[Mapping[str, Any]]:
        owner = self.__dict__.get('_rs_owner')
        return None if owner is None else owner.markdown_profiles

    def cook(self, body: str) -> None:
        super().cook(body)
        owner = self.__dict__.get('_rs_owner')
        if owner is not None:
            owner.compiled(self)


# At most this many names are remembered by `Templates.page` (then they start over), as the
# other framework modules bound theirs (`_views.NAMES_LIMIT`).
NAMES_LIMIT = 1024


class Templates:
    """A ``kitewing.TemplateEngine`` over the templates in ``folder``.

    ``strict_tags``: an unclosed element carrying TAL, METAL or i18n attributes is a
    ``ParseError``. ``strict_names`` (on): a name that could reach outside ``folder`` is not
    found, nor is a ``load:`` path that ends up outside it. ``restricted_namespace``: ``False`` allows attributes such as Alpine.js's ``@click``.
    ``partial_search``: ``'caller'`` (``render_partial`` looks in ``folder``, then in the calling
    template's folder and each one above it, never outside ``folder``) or ``'registered'``
    (``folder`` only). ``markdown``: the ``markdown:`` expression types, as
    ``chameleon_rs.configure(markdown=...)`` takes them, for this object's templates only.
    ``concurrent``: the default of ``template(..., concurrent=...)``.

    ``render(name, model)`` and ``await render_async(name, model)`` render outside a request
    (an email, a feed), returning ``str``; templates see no ``req`` there.
    """

    template_api: ClassVar[int] = 1

    def __init__(
        self,
        folder: str | os.PathLike[str],
        *,
        strict_tags: bool = False,
        strict_names: bool = True,
        restricted_namespace: bool = True,
        partial_search: str = 'caller',
        markdown: _settings.MarkdownSetting = False,
        concurrent: bool = False,
    ) -> None:
        _settings.check_folder(folder)
        if partial_search not in _settings.PARTIAL_SEARCH:
            msg = f'partial_search must be one of {_settings.PARTIAL_SEARCH}, not {partial_search!r}'
            raise ValueError(msg)
        for flag, value in (
            ('strict_tags', strict_tags),
            ('strict_names', strict_names),
            ('restricted_namespace', restricted_namespace),
            ('concurrent', concurrent),
        ):
            if not isinstance(value, bool):
                msg = f'{flag} must be True or False, not {value!r}'
                raise TypeError(msg)
        self._folder = os.path.abspath(os.fspath(folder))
        self._strict_tags = strict_tags
        self._strict_names = strict_names
        self._restricted_namespace = restricted_namespace
        self._partial_search = partial_search
        self._markdown = markdown
        self._markdown_profiles = _settings.markdown_settings(markdown)
        self._concurrent = concurrent
        self._reloading = False
        self._compiles: dict[str, int] = {}
        # Held while `start` compiles (two threads starting at once compile each name once).
        # Never across an `await`: no method here awaits.
        self.lock = threading.RLock()
        # Held while a compile is counted: its own, since a template counts its compile under
        # its own compile lock, which `start` (holding `lock`) may be waiting for.
        self.count_lock = threading.Lock()
        # name -> template, the render's hot path (`page`).
        self.pages: dict[str, KitewingTemplate] = {}
        # file -> its one template (`shared`). Paths can come from requests, and a link in the
        # folder that leads back up gives its files paths without end, so this and the counts
        # start over when they are full (`is_full`).
        self.files: dict[Any, Any] = {}
        # Those that `start` compiled, which `files` always keeps: their names come from code.
        self.started: dict[Any, Any] = {}
        config: dict[str, Any] = {'_rs_owner': self}
        if strict_names:
            config[INSIDE] = (self._folder,)
        if not restricted_namespace:
            config['restricted_namespace'] = False
        if strict_tags:
            config['strict_tags'] = True
        self._loader = OwnedLoader(self._folder, **config)

    def __deepcopy__(self, memo: dict[int, Any]) -> Templates:
        # A deep copy of a template it loaded, or of a model holding one, belongs to it too.
        return self

    def __repr__(self) -> str:
        return f'<chameleon_rs.kitewing.Templates {self._folder!r}>'

    # --- Settings (read-only) -----------------------------------------------------------------

    @property
    def folder(self) -> str:
        return self._folder

    @property
    def strict_tags(self) -> bool:
        return self._strict_tags

    @property
    def strict_names(self) -> bool:
        return self._strict_names

    @property
    def restricted_namespace(self) -> bool:
        return self._restricted_namespace

    @property
    def partial_search(self) -> str:
        return self._partial_search

    @property
    def markdown(self) -> _settings.MarkdownSetting:
        return self._markdown

    @property
    def markdown_profiles(self) -> Mapping[str, _native.MarkdownProfile]:
        return self._markdown_profiles

    @property
    def concurrent(self) -> bool:
        return self._concurrent

    @property
    def reloading(self) -> bool:
        """Whether templates recompile when their files change: on once a ``start`` had
        ``dev=True``, and from then on."""
        return self._reloading

    @property
    def compiles(self) -> dict[str, int]:
        """How many times each template was compiled, by its path in the folder (a copy). The
        counts start over past 4,096 templates more than ``start`` compiled."""
        with self.count_lock:
            return dict(self._compiles)

    # What `chameleon_rs.partials` reads of an owner (`template_folder`, `loader`).
    @property
    def template_folder(self) -> str:
        return self._folder

    @property
    def loader(self) -> OwnedLoader:
        return self._loader

    # --- Kitewing's protocol --------------------------------------------------------------------

    def start(self, names: tuple[str, ...], *, dev: bool) -> None:
        """Compiles each template ``names`` lists and every one it names by a literal path
        (``render_partial('...')``, ``load: ...``), and theirs. Raises the first missing or
        broken one's error (``ValueError('Template not found: ...')``, a ``ParseError``...).
        ``dev``: reloading on, for good."""
        if dev:
            self._reloading = True
        with self.lock:
            for name in names:
                self.compile_tree(self.page(name))

    def render_page(self, name: str, model: dict[str, Any], req: Any, options: Mapping[str, Any]) -> bytes:
        """A ``def`` view's page, synchronously, as UTF-8 ``bytes``."""
        return _native.render_view(self.page(name), model, req, as_bytes=True, refuse_awaitables=True)  # type: ignore[no-any-return]

    def render_page_async(self, name: str, model: dict[str, Any], req: Any, options: Mapping[str, Any]) -> Any:
        """An ``async def`` view's page: an awaitable of its UTF-8 ``bytes``."""
        concurrent = options.get('concurrent', self._concurrent) if options else self._concurrent
        return _native.render_view(self.page(name), model, req, run_async=True, concurrent=concurrent, as_bytes=True)

    # --- Renders outside a request --------------------------------------------------------------

    def render(self, name: str, model: Optional[Mapping[str, Any]] = None) -> str:
        """``name`` rendered with ``model``, outside a request (no ``req``), synchronously: an
        awaitable value raises ``TypeError``."""
        return _native.render_view(self.page(name), as_dict(model), refuse_awaitables=True)  # type: ignore[no-any-return]

    async def render_async(self, name: str, model: Optional[Mapping[str, Any]] = None) -> str:
        """``name`` rendered with ``model``, outside a request (no ``req``), awaiting awaitable
        values."""
        return await _native.render_view(  # type: ignore[no-any-return]
            self.page(name), as_dict(model), run_async=True, concurrent=self._concurrent
        )

    # --- Loading ----------------------------------------------------------------------------------

    def page(self, name: str) -> Any:
        """The template ``name`` names in the folder (loaded, compiled when first rendered)."""
        found = self.pages.get(name)
        if found is not None and not self._reloading:
            return found
        if not isinstance(name, str):
            msg = f'a template name is a str, not {name!r}'
            raise TypeError(msg)
        if self._strict_names and outside_folder(name):
            msg = f'Template not found: {name.strip()}.'
            raise ValueError(msg)
        found = self._loader.load(view_spelling(self._loader, name, self._strict_names))
        if len(self.pages) >= NAMES_LIMIT:
            self.pages.clear()
        self.pages[name] = found
        return found

    def shared(self, template: Any) -> Any:
        """The one template for ``template``'s file: the first loaded, whichever way (a name, a
        partial, ``load:``)."""
        key = file_key(template)
        if key is None:
            return template
        found = self.files.get(key)
        if found is not None:
            return found
        if self.is_full(self.files):
            self.files = dict(self.started)
        return self.files.setdefault(key, template)

    def is_full(self, entries: dict[Any, Any]) -> bool:
        return len(entries) >= base_loader.FILES_LIMIT + len(self.started)

    def compiled(self, template: Any) -> None:
        """Counts a compile of ``template`` (``compiles``)."""
        filename = str(getattr(template, 'filename', ''))
        try:
            relative = os.path.relpath(filename, self._folder)
        except ValueError:
            relative = filename
        key = filename if relative.startswith('..') else relative.replace(os.sep, '/')
        with self.count_lock:
            if key not in self._compiles and self.is_full(self._compiles):
                self._compiles.clear()
            self._compiles[key] = self._compiles.get(key, 0) + 1

    def compile_tree(self, root: Any) -> None:
        from chameleon_rs.partials import resolve

        pending = [root]
        seen: set[int] = set()
        while pending:
            current = pending.pop()
            if id(current) in seen:
                continue
            seen.add(id(current))
            current.cook_check()
            key = file_key(current)
            if key is not None:
                self.started.setdefault(key, current)
            program = current._compiled[0]
            for kind, path in program.literal_paths():
                if kind == 'partial':
                    pending.append(resolve(current, path))
                else:
                    pending.append(current._loader(path))


def file_key(template: Any) -> Optional[tuple[type[Any], str]]:
    """What ``Templates`` keeps ``template`` under: ``None`` for one from a package, or without a file."""
    filename = getattr(template, 'filename', None)
    if not isinstance(filename, str) or getattr(template, 'package_name', None) is not None:
        return None
    return type(template), filename


def as_dict(model: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    if model is None:
        return {}
    # A dict as it is (the render copies it into its scope), any other mapping copied.
    return model if isinstance(model, dict) else dict(model)
