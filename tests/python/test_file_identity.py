"""Which file a template name loads: hard links, files a filesystem gives one inode number or none,
package folders, and the cached lookups that must follow them."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path
from typing import Any

import chameleon
import chameleon_rs
import chameleon_rs.web
import pytest
from chameleon_rs import PageTemplateFile, PageTemplateLoader, _settings
from chameleon_rs.partials import render_partial


def starlette_templates(directory: Any, **options: Any) -> Any:
    """`chameleon_rs.starlette.Templates`, whose names load the way every web integration's do."""
    pytest.importorskip('starlette')
    from chameleon_rs.starlette import Templates

    return Templates(directory, **options)


def test_a_replaced_hard_link_no_longer_loads_for_the_other_name(tmp_path: Path) -> None:
    # A deployment replaces `a.pt` (a new file renamed over it) and `b.pt` keeps the old content, so
    # `b.pt` must not go on loading by the first spelling seen of its file.
    (tmp_path / 'a.pt').write_text('first')
    os.link(tmp_path / 'a.pt', tmp_path / 'b.pt')
    engine = starlette_templates(str(tmp_path), auto_reload=True)
    assert engine.get_template('a.pt')() == engine.get_template('b.pt')() == 'first'
    (tmp_path / 'next.pt').write_text('replacement')
    os.replace(tmp_path / 'next.pt', tmp_path / 'a.pt')
    assert engine.get_template('b.pt')() == 'first'
    assert engine.get_template('a.pt')() == 'replacement'


@pytest.mark.parametrize('replaced', ['a', 'b'])
@pytest.mark.parametrize('folder', ['registered', 'caller'])
def test_a_replaced_hard_link_parts_from_the_other_partial(tmp_path: Path, folder: str, replaced: str) -> None:
    # Either name of the link replaced, found in the partials folder or next to the caller: each
    # name renders its own file.
    (tmp_path / 'a.pt').write_text('first')
    os.link(tmp_path / 'a.pt', tmp_path / 'b.pt')
    if folder == 'registered':
        chameleon_rs.configure(template_folder=str(tmp_path), auto_reload=True)

        def render(name: str) -> str:
            return render_partial(name).html_text

    else:
        (tmp_path / 'page.pt').write_text('${render_partial(name)}')
        page = PageTemplateFile(tmp_path / 'page.pt', auto_reload=True)

        def render(name: str) -> str:
            return page(name=name)

    try:
        assert render('a.pt') == render('b.pt') == 'first'
        (tmp_path / 'next.pt').write_text('replacement')
        os.replace(tmp_path / 'next.pt', tmp_path / f'{replaced}.pt')
        want = {name: (tmp_path / name).read_text() for name in ('a.pt', 'b.pt')}
        assert {name: render(name) for name in want} == want
    finally:
        _settings.clear()


def test_a_template_subclass_that_reloads_is_not_name_cached(tmp_path: Path) -> None:
    # `get_template` remembers names only when templates don't reload: the loader's template
    # class decides (a subclass's own `auto_reload`), not the base class default.
    from chameleon_rs.litestar import ChameleonEngine

    class Reloading(PageTemplateFile):
        auto_reload = True

    (tmp_path / 'a.pt').write_text('first')
    os.link(tmp_path / 'a.pt', tmp_path / 'b.pt')
    engine = ChameleonEngine.from_loader(PageTemplateLoader(str(tmp_path), formats={'xml': Reloading}))
    assert engine.get_template('a.pt').render() == engine.get_template('b.pt').render() == 'first'
    (tmp_path / 'next.pt').write_text('replacement')
    os.replace(tmp_path / 'next.pt', tmp_path / 'a.pt')
    assert engine.get_template('b.pt').render() == 'first'


@pytest.mark.parametrize('lookup', ['registered', 'caller', 'templates'])
def test_files_without_inode_numbers_are_not_one_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lookup: str
) -> None:
    # Filesystems without file IDs (FAT, exFAT, some network or FUSE mounts) report inode 0 for
    # every file, so device and inode don't identify one.
    real_stat = os.stat

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        info = real_stat(path, *args, **kwargs)
        return os.stat_result((info.st_mode, 0, *tuple(info)[2:]))

    (tmp_path / 'login.pt').write_text('login')
    (tmp_path / 'profile.pt').write_text('profile')
    monkeypatch.setattr(os, 'stat', stat)
    if lookup == 'registered':
        chameleon_rs.configure(template_folder=str(tmp_path))

        def render(name: str) -> str:
            return render_partial(name).html_text

    elif lookup == 'caller':
        (tmp_path / 'page.pt').write_text('${render_partial(name)}')
        page = PageTemplateFile(tmp_path / 'page.pt')

        def render(name: str) -> str:
            return page(name=name)

    else:
        engine = starlette_templates(str(tmp_path))

        def render(name: str) -> str:
            return engine.get_template(name)()

    try:
        assert [render('login.pt'), render('profile.pt'), render('login.pt')] == ['login', 'profile', 'login']
    finally:
        _settings.clear()


def test_files_with_one_shared_inode_number_are_not_one_file(tmp_path: Path, monkeypatch: Any) -> None:
    # Some FUSE, overlay and network mounts give different files the same nonzero inode.
    (tmp_path / 'login.pt').write_text('login')
    (tmp_path / 'profile.pt').write_text('profile')
    real = os.stat

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        info = real(path, *args, **kwargs)
        return os.stat_result((info.st_mode, 12345, 1, *tuple(info)[3:]))

    monkeypatch.setattr(os, 'stat', stat)
    engine = starlette_templates(str(tmp_path))
    assert (engine.get_template('login.pt')(), engine.get_template('profile.pt')()) == ('login', 'profile')
    chameleon_rs.configure(template_folder=str(tmp_path))
    try:
        assert render_partial('profile.pt').html_text == 'profile'
        assert render_partial('login.pt').html_text == 'login'
    finally:
        _settings.clear()


def test_more_files_than_the_name_caches_hold_compile_once_per_file(tmp_path: Path) -> None:
    # Past 1,024 files the identities of files that still exist are kept: without them, each new
    # spelling of a file (case, on a case-insensitive filesystem) would compile it again.
    count = 1030
    for i in range(count):
        (tmp_path / f'file{i:04d}.pt').write_text('x')
    if not (tmp_path / 'FILE0000.PT').exists():
        pytest.skip('a case-sensitive filesystem: each spelling is another file')
    engine = starlette_templates(str(tmp_path), auto_reload=False)
    for pattern in ('file{:04d}.pt', 'FILE{:04d}.PT', 'File{:04d}.pt'):
        for i in range(count):
            assert engine.get_template(pattern.format(i))() == 'x'
        assert len(engine.loader.registry) == count


def test_a_package_folder_first_in_the_search_path_is_not_shadowed(tmp_path: Path, monkeypatch: Any) -> None:
    # The loader tries directories and package folders in order, so `a.pt` is the package's. `b.pt`,
    # a hard link to the directory's `a.pt`, must not be served the package's file.
    package = tmp_path / 'mixpkg'
    (package / 'tpl').mkdir(parents=True)
    (package / '__init__.py').write_text('')
    (package / 'tpl' / 'a.pt').write_text('package a')
    directory = tmp_path / 'dir'
    directory.mkdir()
    (directory / 'a.pt').write_text('directory a')
    os.link(directory / 'a.pt', directory / 'b.pt')
    monkeypatch.syspath_prepend(str(tmp_path))
    engine = starlette_templates(['mixpkg:tpl', str(directory)])
    assert engine.get_template('a.pt')() == 'package a'
    assert engine.get_template('b.pt')() == 'directory a'


def test_the_names_left_of_a_replaced_hard_link_share_a_template(tmp_path: Path) -> None:
    # Two of three names still are the file, whose first spelling seen was the one replaced.
    (tmp_path / 'a.pt').write_text('first')
    os.link(tmp_path / 'a.pt', tmp_path / 'b.pt')
    os.link(tmp_path / 'a.pt', tmp_path / 'c.pt')
    engine = starlette_templates(str(tmp_path), auto_reload=True)
    assert engine.get_template('a.pt')() == 'first'
    (tmp_path / 'next.pt').write_text('replacement')
    os.replace(tmp_path / 'next.pt', tmp_path / 'a.pt')
    assert engine.get_template('b.pt')() == 'first'
    assert engine.get_template('c.pt') is engine.get_template('b.pt')
    assert engine.get_template('a.pt')() == 'replacement'


def test_a_file_replaced_many_times_does_not_grow_the_spellings_kept(tmp_path: Path) -> None:
    page, coming = tmp_path / 'page.pt', tmp_path / 'next.pt'
    page.write_text('0')
    engine = starlette_templates(str(tmp_path), auto_reload=True)
    # Each new file is another identity (unless the filesystem gives it an old file's inode number).
    for n in range(1, 2500):
        coming.write_text(str(n))
        os.replace(coming, page)
        assert engine.get_template('page.pt')
    assert len(engine.loader.__dict__['_rs_spellings']) < 2100


def test_templates_in_a_zipped_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with zipfile.ZipFile(tmp_path / 'packages.zip', 'w') as archive:
        archive.writestr('zipped_pkg/__init__.py', '')
        archive.writestr('zipped_pkg/tpl/a.pt', '<p>zipped ${x}</p>')
        archive.writestr('zipped_pkg/tpl/sub/b.pt', '<b/>')
    monkeypatch.syspath_prepend(str(tmp_path / 'packages.zip'))
    for module in (chameleon, chameleon_rs):
        assert module.PageTemplateLoader(['zipped_pkg:tpl'])['a.pt'](x=1) == '<p>zipped 1</p>'
    engine = starlette_templates(['zipped_pkg:tpl'])
    assert engine.get_template('a.pt')(x=1) == '<p>zipped 1</p>'
    # A folder, and another spelling of a name: a zip's names are case-sensitive.
    for name in ('sub', 'A.pt'):
        with pytest.raises(chameleon_rs.web.TemplateNotFound):
            engine.get_template(name)
    with pytest.raises(chameleon_rs.web.TemplateNotFound):
        starlette_templates(['no_such_package:tpl']).get_template('a.pt')
