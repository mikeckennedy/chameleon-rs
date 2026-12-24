"""Which file a template name is: the folders a partial is looked for in, whether a path stays
inside its folder, and one identity for a file however its name is spelled."""

from __future__ import annotations

import os
import posixpath
import stat
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from typing import Any, Optional

from chameleon_rs import _settings


def search_folders(caller: Any, settings: Any, owned: bool = False) -> list[tuple[str, str]]:
    """``(folder, root)`` pairs: the caller's search path (without its own folder, which comes
    next), each its own root; then its folder and each one above it, up to the outermost root
    that holds it: a configured folder (partials' or an integration's), a search path entry or its
    package's ``templates`` folder (``package_templates``). An ``owned`` caller's root is its
    owner's folder (``settings``) alone, never a process-wide one."""
    paths = [
        os.path.abspath(p) for p in getattr(caller, '_partial_paths', ()) if isinstance(p, str) and not is_package(p)
    ]
    folders = [(p, p) for p in paths]
    filename = getattr(caller, 'filename', None)
    if isinstance(filename, str) and os.path.isabs(filename) and getattr(caller, 'package_name', None) is None:
        here = os.path.dirname(os.path.normpath(filename))
        configured = [os.path.abspath(settings.template_folder)] if owned else configured_folders(settings)
        roots = [*paths, *configured]
        if not owned or not any(is_inside(here, r) for r in roots):
            # It gives `here` itself at least, so there always is a root.
            roots.append(package_templates(here))
        root = min((r for r in roots if is_inside(here, r)), key=lambda r: len(path_key(r)))
        while True:
            folders.append((here, root))
            parent = os.path.dirname(here)
            if path_key(here) == path_key(root) or parent == here:
                break
            here = parent
    return folders


def configured_folders(settings: Optional[_settings.Settings]) -> list[str]:
    # The integrations' too: some setups fill only their own slot.
    slots = [settings, _settings.partials, *_settings.views.values()]
    return [os.path.abspath(s.template_folder) for s in slots if s is not None]


def package_templates(here: str) -> str:
    """The nearest folder named ``templates`` at or above ``here`` whose parent is a Python
    package (has an ``__init__.py``), as a Pyramid app has; otherwise ``here``."""
    folder = here
    while True:
        parent = os.path.dirname(folder)
        if os.path.basename(folder) == 'templates':
            return folder if os.path.isfile(os.path.join(parent, '__init__.py')) else here
        if parent == folder or os.path.isfile(os.path.join(folder, '__init__.py')):
            # The filesystem root, or the package itself, passed with no `templates` folder.
            return here
        folder = parent


def is_package(path: str) -> bool:
    # `package:folder` entries (package resources) are not searched for partials.
    return not os.path.isabs(path) and ':' in path


def in_folder(spec: str, folder: str) -> bool:
    """Whether ``spec`` names a file inside ``folder``: not absolute, not a package spec
    (``pkg:path``, which the loader would read from that package), and no ``..`` out of it
    (one that stays inside is fine). Lexical, so a symlink inside the folder is followed."""
    if not spec or os.path.isabs(spec) or ':' in spec or '\0' in spec:
        return False
    root = os.path.abspath(folder)
    return is_inside(os.path.join(root, spec), root)


# The template folders that are in no settings slot: a `Templates`'s or a Flask app's own, those
# given together in one tuple (as keys, in order: there is no concurrent set). Kept for good, so what
# loads doesn't depend on whether the object is still there.
OWN_FOLDERS: dict[tuple[str, ...], None] = {}


def template_folders(roots: Iterable[str]) -> Iterator[list[str]]:
    """The folders a ``load:`` in a template of the folders ``roots`` may read from: these, a
    configured one (the partials' folder may be inside the views', or beside it), or those of an app
    or a ``Templates`` that hold one of ``roots`` (partials registered in a folder of it)."""
    roots = list(roots)
    yield [*roots, *configured_folders(None)]
    for own in list(OWN_FOLDERS):
        folders = list(own)
        if any(in_any(root, folders) for root in roots):
            yield folders


def in_any(path: str, folders: list[str]) -> bool:
    """Whether ``path`` is in one of ``folders``: by the path, so a symlink inside the folder is
    followed; or by the file, for a folder that has two paths (``/var`` and ``/private/var`` on
    macOS, or another case)."""
    if any(is_inside(path, folder) for folder in folders):
        return True
    if '\0' in path:
        return False
    try:
        path = os.path.realpath(path)
    except ValueError:
        # No file has this name (a lone surrogate).
        return False
    return any(is_inside(path, root) or in_other_case(path, root) for root in map(os.path.realpath, folders))


def loaded_path(path: str, folders: list[str]) -> Optional[str]:
    """The path to load ``path`` by, which is ``in_any`` of ``folders``. One that is in a folder only
    by the file is spelled from that folder: through links to a folder further up a file has paths
    without end (``/proc/self/root/proc/self/root/...`` on Linux). ``None`` if it has left the
    folders since."""
    if any(is_inside(path, folder) for folder in folders):
        return path
    head, rest = os.path.split(path)
    while rest:
        for folder in folders:
            try:
                if os.path.samefile(head, folder):
                    return os.path.normpath(os.path.join(folder, os.path.relpath(path, head)))
            except OSError:
                continue
        head, rest = os.path.split(head)
    # A link to the file itself.
    path = os.path.realpath(path)
    return path if any(is_inside(path, os.path.realpath(folder)) for folder in folders) else None


def in_other_case(path: str, root: str) -> bool:
    """Whether ``path`` is in ``root`` spelled in another case or Unicode form, on a filesystem
    that ignores them (both are resolved paths)."""
    # The one folder above `path` as deep as `root`.
    path = os.sep.join(path.split(os.sep)[: root.count(os.sep) + 1])
    if fold(path) != fold(root):
        return False
    try:
        return os.path.samefile(path, root)
    except OSError:
        return False


def fold(path: str) -> str:
    return unicodedata.normalize('NFC', path).casefold()


def is_inside(path: str, root: str) -> bool:
    try:
        root_key = path_key(root)
        return os.path.commonpath([path_key(path), root_key]) == root_key
    except ValueError:
        # Different drives (Windows).
        return False


def path_key(path: str) -> str:
    """A path as comparisons see it: absolute, normalized, case-folded where the platform
    folds (Windows), and with a leading `//` as `/`, as `commonpath` gives it."""
    return os.path.commonpath([os.path.normcase(os.path.abspath(path))])


# The longest template name, in characters, that is looked for or remembered: past the longest path
# systems open. Names can come from requests, which may be megabytes long.
NAME_LENGTH = 4096


def too_long(name: str) -> bool:
    return len(name) > NAME_LENGTH


def shown(name: str) -> str:
    """``name`` for an error message."""
    return f'{name[:200]}... ({len(name)} characters)' if too_long(name) else name


def one_spelling(template_file: str) -> str:
    """The one spelling of a path its lookups and caches use: ``./a//b/../c.pt`` is ``a/c.pt``.
    Each spelling would otherwise compile and keep its own copy of the same file (a name built
    from request data could grow the caches without bound)."""
    spec = template_file.strip()
    return posixpath.normpath(spec) if spec else spec


# A file's identity (`stat_identity`): device and inode, plus the folded resolved path of a
# file with one link; device and resolved path where there are no inodes.
type FileId = tuple[int, int | str] | tuple[int, int, str]


def file_id(path: str) -> Optional[FileId]:
    """The file at ``path`` (device and inode), or ``None`` if there is no regular file: one
    identity for every spelling that opens it (case, Unicode form, `..` through a symlink)."""
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    return stat_identity(path, info) if stat.S_ISREG(info.st_mode) else None


def stat_identity(path: str, info: os.stat_result) -> FileId:
    """The identity of the file ``path`` that ``info`` (its ``stat``) describes: device and inode
    where they can be trusted. Taking one file for another would render the wrong template.

    - An inode of 0 is no identity: filesystems without file IDs (FAT, exFAT and some network or
      FUSE mounts, notably on Windows) report it for every file. Such a file is known by its
      resolved path (spellings that only differ in case then load it once each).
    - Some FUSE, overlay and network mounts give different files the same nonzero inode. A file
      with one link has one name, so its resolved path is part of its identity too, folded for
      filesystems that ignore case and Unicode form.
    - A hard-linked file (several links) is known by device and inode, so its names share a
      template."""
    if not info.st_ino:
        return (info.st_dev, os.path.normcase(os.path.realpath(path)))
    if info.st_nlink > 1:
        return (info.st_dev, info.st_ino)
    return (info.st_dev, info.st_ino, fold(os.path.realpath(path)))


# How many names a cache holds before it is emptied or pruned: names can come from requests.
CACHE_LIMIT = 1024


def remembered_spelling(owner: Any, identity: FileId, name: str, current: Callable[[str], Any]) -> str:
    """The first spelling seen of the file ``identity`` (``_rs_spellings`` on ``owner``), if it
    still names that file (``current(first)``); otherwise ``name``, remembered from now on. Two
    names of one file (hard links, or spellings on a case-insensitive filesystem) part when a
    deployment replaces one of them (a new file, atomically renamed over it): the other would
    otherwise keep loading the replacement.

    Each replaced file leaves its old identity behind: past ``CACHE_LIMIT`` entries (or twice
    those left last time) the ones no file has any more are dropped. The others must stay, or
    each new spelling of a file would compile it again."""
    spellings = owner.__dict__.setdefault('_rs_spellings', {})
    first = spellings.get(identity)
    if first == name:
        return name
    if first is None or current(first) != identity:
        if len(spellings) >= owner.__dict__.get('_rs_spellings_limit', CACHE_LIMIT):
            for key, spelled in list(spellings.items()):
                if current(spelled) != key:
                    spellings.pop(key, None)
            owner.__dict__['_rs_spellings_limit'] = max(CACHE_LIMIT, 2 * len(spellings))
        if first is None:
            # Threads meeting a file under different spellings at once all take the first one
            # stored (`setdefault` is atomic, free-threaded builds included), so the loader
            # compiles it once.
            first = spellings.setdefault(identity, name)
        else:
            spellings[identity] = first = name
    return first  # type: ignore[no-any-return]
