# Ported from Chameleon's src/chameleon/loader.py (`cache`, `import_package_resource`,
# `TemplateLoader`, `MemoryLoader`, `ModuleLoader`), modified: type annotations; `cache`
# stores with `setdefault`, so concurrent loads share one template, and doesn't store one with no
# file; a loader can be deep-copied while it loads; search paths and specs may be `os.PathLike`
# (malthe/chameleon#342); templates loaded by name load others only from the template folder, unless
# `strict_names` is off (`load_inside`). chameleon-rs does not compile templates into Python modules, so
# `MemoryLoader` and `ModuleLoader` are kept only for code that uses them directly (and as a
# template's `loader` attribute).
"""Template loading by path spec: what the ``load:`` expression type calls (as the
``__loader`` template builtin of file templates) and what ``PageTemplateLoader`` builds on."""

from __future__ import annotations

import contextlib
import copy
import functools
import importlib.resources
import logging
import os
import posixpath
import py_compile
import shutil
import sys
import tempfile
import warnings
from collections.abc import Callable, Generator, Iterable, Sequence
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from threading import RLock
from typing import TYPE_CHECKING, Any, Optional, cast

if TYPE_CHECKING:
    from importlib.resources.abc import Traversable

lock = RLock()
acquire_lock = lock.acquire
release_lock = lock.release
del lock

log = logging.getLogger('chameleon.loader')


def search_paths(search_path: Optional[Iterable[str | os.PathLike[str]] | str | os.PathLike[str]]) -> list[str]:
    """A search path argument as a list of strings: one path or a sequence of them, each a
    string or an ``os.PathLike`` (Chameleon accepts only strings)."""
    if search_path is None:
        return []
    if isinstance(search_path, (str, os.PathLike)):
        search_path = [search_path]
    return [os.fspath(path) for path in search_path]


def cache[F: Callable[..., Any]](func: F) -> F:
    def load(self: Any, *args: Any, **kwargs: Any) -> Any:
        template = self.registry.get(args)
        if template is None:
            if self.kwargs.get(INSIDE) is not None:
                # The usual `load: x.pt` comes with its space, and the registry has names without.
                if args and isinstance(args[0], str):
                    template = self.registry.get((args[0].strip(), *args[1:]))
                    if template is not None:
                        return template
                return load_inside(func, self, *args, **kwargs)
            # Threads loading the same spec at once may each create a template; `setdefault`
            # (atomic on a dict, free-threaded builds included) makes them all use the first.
            template = func(self, *args, **kwargs)
            if is_missing(template):
                # Not kept: an absolute path or a package spec is taken as it is, and a
                # directory for a template, so names built from request data could grow the
                # registry without bound, one entry per name and spelling. Reading this
                # template raises.
                return template
            template = self.registry.setdefault(args, template)
        return template

    return cast('F', load)


def is_missing(template: Any) -> bool:
    """Whether a file template has no file to read: none of that name, or a directory, which
    the loader takes for a template under every spelling it is asked for (``False`` for any
    other template)."""
    filename = getattr(template, 'filename', None)
    if not isinstance(filename, str):
        return False
    package = getattr(template, 'package_name', None)
    if package is None:
        return not os.path.isfile(filename)
    # A package that can't be looked in has no file to read either.
    found = False
    try:
        with import_package_resource(package) as files:
            found = bool(files.joinpath(filename).is_file())
    except Exception:  # noqa: BLE001, S110 - the template's own read raises it, when it loads
        pass
    return not found


@contextlib.contextmanager
def import_package_resource(name: str) -> Generator[Traversable, None, None]:
    path = importlib.resources.files(name)
    yield path
    # Closes the zip file that is the `root` of a `zipfile.Path`. `root` is not part of the
    # `Traversable` protocol: a namespace package's `MultiplexedPath` has none, so this raises
    # `AttributeError` for one, as in Chameleon.
    root = path.root  # ty: ignore[unresolved-attribute]
    if hasattr(root, 'close'):
        root.close()


class Registry(dict[tuple[Any, ...], Any]):
    """The templates a loader has loaded. Other threads may load more while it is copied."""

    __slots__ = ()

    def __copy__(self) -> Registry:
        return Registry(self.copy())

    def __deepcopy__(self, memo: dict[int, Any]) -> Registry:
        registry = Registry()
        # First: a template's own loader may be this one.
        memo[id(self)] = registry
        # Copied in one step, then item by item.
        registry.update(copy.deepcopy(self.copy(), memo))
        return registry


# The template setting that keeps what templates load inside its folders: a tuple of them, set
# wherever templates load by name unless `strict_names` is off. Like any setting, a template passes
# it on to its own loader, and so to the templates it loads, and to the partials it finds.
INSIDE = '_rs_inside'


# The longest template name, in characters, that is looked for or remembered: past the longest path
# systems open. Names can come from requests, which may be megabytes long.
NAME_LENGTH = 4096


# How many templates one loader keeps when names may come from requests, and how many names: more
# than a site has. A link in the folder that leads back up gives its files paths without end.
FILES_LIMIT = 4096


def load_inside(func: Callable[..., Any], loader: Any, spec: str | os.PathLike[str], *args: Any, **kwargs: Any) -> Any:
    """``TemplateLoader.load`` when templates load only from the template folder (``INSIDE``).

    A path may come from request data, so the registry keeps one entry per path, not per
    spelling (``./a//b.pt``), and one template per file where case doesn't matter. Both start
    over when they are full."""
    # Every render comes here for a spelling that isn't the one kept, such as `load: ./x.pt`:
    # nothing slow, an import included, before the lookup.
    spec = os.fspath(spec).strip()
    if len(spec) > NAME_LENGTH:
        raise not_found(spec)
    if loader.default_extension is not None and '.' not in spec:
        spec += loader.default_extension
    key = (os.path.normpath(spec), *args)
    template = loader.registry.get(key)
    if template is not None:
        return template
    from chameleon_rs._files import fold

    alone = '_rs_owner' in loader.kwargs
    path, as_written = find_inside(spec, loader.search_path, loader.kwargs[INSIDE], alone)
    path = os.path.abspath(path)
    # By path, ignoring case and Unicode form.
    files = loader.__dict__.setdefault('_rs_files', Registry())
    folded = (fold(path), *args)
    template = files.get(folded)
    if template is not None and template.filename != path:
        if is_same_file(template.filename, path):
            # Found again each time: there are too many spellings to keep.
            return template
        template = None
    if template is None:
        template = func(loader, path, *args, **kwargs)
        if is_missing(template):
            return template
        if len(files) >= FILES_LIMIT:
            files.clear()
        first = files.setdefault(folded, template)
        if first.filename == path:
            template = first
    if not as_written or climbs_out(key[0], loader.search_path):
        # Found again each time, too: `../` past the filesystem's root changes nothing, so any
        # number of them is this file.
        return template
    if len(loader.registry) >= FILES_LIMIT:
        # The templates themselves are in `files`.
        loader.registry.clear()
    return loader.registry.setdefault(key, template)


def climbs_out(name: str, search_path: Iterable[str]) -> bool:
    """Whether the normalized ``name`` starts with more ``..`` than any folder is deep."""
    if not name.startswith(os.pardir):
        return False
    pieces = name.split(os.sep)
    ups = next((i for i, piece in enumerate(pieces) if piece != os.pardir), len(pieces))
    return ups > max((os.path.abspath(folder).count(os.sep) for folder in search_path), default=0)


def is_same_file(first: str, second: str) -> bool:
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def find_inside(
    spec: str, search_path: Iterable[str], inside: tuple[str, ...], alone: bool = False
) -> tuple[str, bool]:
    """The file ``spec`` names, from the folders of ``search_path`` in order, if it is in a
    template folder (``inside``, the search path's own, or a configured one):
    ``../shared/layout.pt`` is fine from its ``pages`` folder. And whether that is its path as
    written, not another one of the same file (``loaded_path``). ``alone``: only ``inside`` counts,
    for templates whose settings are their owner's (``partials.owner_of``)."""
    from chameleon_rs._files import in_any, is_package, loaded_path, template_folders

    outside = bool(spec)
    if spec and not is_package(spec):
        # The search path as it is now: code may append to it, and it has a template's own folder.
        folders = [folder for folder in search_path if not is_package(folder)]
        roots = (*inside, *folders)
        for folder in [''] if os.path.isabs(spec) else folders:
            # Normalized, and loaded as such: after a symlink the filesystem's `..` is another
            # folder than the path's.
            path = os.path.normpath(os.path.join(folder, spec))
            allowed = [list(inside)] if alone else template_folders(roots)
            within = next((folders for folders in allowed if in_any(path, folders)), None)
            if within is not None:
                outside = False
                found = loaded_path(path, within) if os.path.exists(path) else None
                if found is not None:
                    return found, found == path
    raise not_found(spec, outside)


def not_found(spec: str, outside: bool = False) -> ValueError:
    """The error for a template there is none of, or that ``strict_names`` refuses."""
    # `_views.is_not_found` knows it by its start.
    from chameleon_rs._files import shown

    why = ' It is outside the template folder, and strict_names is on.' if outside else ''
    return ValueError(f'Template not found: {shown(spec)}.{why}')


class TemplateLoader:
    """Template loader class.

    To load templates using relative filenames, pass a sequence of paths (or a single path)
    as ``search_path``.

    To apply a default filename extension to inputs which do not have an extension already
    (i.e. no dot), provide this as ``default_extension`` (e.g. ``'.pt'``).

    Additional keyword-arguments will be passed on to the template constructor.
    """

    default_extension: Optional[str] = None
    registry: dict[tuple[Any, ...], Any]

    def __init__(
        self,
        search_path: Optional[Iterable[str | os.PathLike[str]] | str | os.PathLike[str]] = None,
        default_extension: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        # A list or tuple of strings is kept as is, as in Chameleon (code may append to
        # `loader.search_path` later).
        paths: Sequence[str]
        if isinstance(search_path, (list, tuple)) and all(isinstance(path, str) for path in search_path):
            paths = cast('Sequence[str]', search_path)
        else:
            paths = search_paths(search_path)
        if default_extension is not None:
            self.default_extension = '.' + default_extension.lstrip('.')
        self.search_path = paths
        self.registry = Registry()
        self.kwargs = kwargs

    @cache
    def load(self, spec: str | os.PathLike[str], cls: Any = None) -> Any:
        if cls is None:
            raise ValueError('Unbound template loader.')

        spec = os.fspath(spec).strip()

        if self.default_extension is not None and '.' not in spec:
            spec += self.default_extension

        package_name = None
        kwargs = self.kwargs

        if INSIDE in kwargs:
            # `load_inside` found the file. The template keeps its folders if the process changes
            # directory.
            kwargs = {**kwargs, INSIDE: tuple(map(os.path.abspath, kwargs[INSIDE]))}
        elif not os.path.isabs(spec):
            if ':' in spec:
                package_name, spec = spec.split(':', 1)
            else:
                for path in self.search_path:
                    if not os.path.isabs(path) and ':' in path:
                        package_name, path = path.split(':', 1)
                        with import_package_resource(package_name) as files:
                            # `exists` (a `pathlib.Path` or `zipfile.Path` method) is not part
                            # of the `Traversable` protocol (a `MultiplexedPath` lacks it: as in
                            # Chameleon, see `import_package_resource`).
                            if files.joinpath(path).joinpath(spec).exists():  # ty: ignore[unresolved-attribute]
                                spec = posixpath.join(path, spec)
                                break
                    else:
                        path = os.path.join(path, spec)
                        if os.path.exists(path):
                            package_name = None
                            spec = path
                            break
                else:
                    raise not_found(spec)

        return cls(spec, search_path=self.search_path, package_name=package_name, **kwargs)

    def bind(self, cls: Any) -> Callable[[str], Any]:
        return functools.partial(self.load, cls=cls)


class MemoryLoader:
    def build(self, source: str, filename: str) -> dict[str, Any]:
        code = compile(source, filename, 'exec')
        env: dict[str, Any] = {}
        exec(code, env)  # noqa: S102 - Chameleon's module loader
        return env

    def get(self, name: str) -> None:
        return None


class ModuleLoader:
    def __init__(self, path: str, remove: bool = False) -> None:
        self.path = path
        self.remove = remove

    def __del__(self, shutil: Any = shutil) -> None:
        if not self.remove:
            return
        try:
            shutil.rmtree(self.path)
        except BaseException:  # noqa: BLE001 - as in Chameleon
            warnings.warn(f'Could not clean up temporary file path: {self.path}', stacklevel=1)

    def get(self, filename: str) -> Optional[dict[str, Any]]:
        path = os.path.join(self.path, filename)
        if os.path.exists(path):
            log.debug('loading module from cache: %s.', filename)
            base, _ext = os.path.splitext(filename)
            return self._load(base, path)
        log.debug('cache miss: %s', filename)
        return None

    def build(self, source: str, filename: str) -> dict[str, Any]:
        acquire_lock()
        try:
            base, _ext = os.path.splitext(filename)
            name = os.path.join(self.path, base + '.py')

            log.debug('writing source to disk (%d bytes).', len(source))
            fd, fn = tempfile.mkstemp(prefix=base, suffix='.tmp', dir=self.path)
            temp = os.fdopen(fd, 'wb')
            encoded = source.encode('utf-8')
            header = b'# -*- coding: utf-8 -*-\n'

            try:
                try:
                    temp.write(header)
                    temp.write(encoded)
                finally:
                    temp.close()
            except BaseException:
                os.remove(fn)
                raise

            os.rename(fn, name)
            log.debug('compiling %s into byte-code...', filename)
            py_compile.compile(name)

            return self._load(base, name)
        finally:
            release_lock()

    def _load(self, base: str, filename: str) -> dict[str, Any]:
        acquire_lock()
        try:
            module = sys.modules.get(base)
            if module is None:
                loader = SourceFileLoader(base, filename)
                spec = spec_from_loader(base, loader)
                if spec is None:
                    raise ModuleNotFoundError(f'{base} ({filename})')
                module = module_from_spec(spec)
                loader.exec_module(module)
                sys.modules[base] = module
        finally:
            release_lock()

        return module.__dict__
