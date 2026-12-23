#!/usr/bin/env python3
# Copied from chameleon_partials (https://github.com/mikeckennedy/chameleon_partials,
# scripts/build_docs.py), modified: the site is mirrored into site/, not docs/.
"""Build the docs and mirror the static site into the committed site/ folder, which nginx serves.

The sources are in ``docs-source/``, with ``great-docs.yml`` at the repo root. Great Docs renders the
site to ``great-docs/_site/``, which is git-ignored and regenerated on every build.

Run it with the project's virtualenv interpreter, after ``make build`` (the examples in the
pages import chameleon_rs), e.g.::

    venv/bin/python scripts/build_docs.py            # --check: build only, leave site/ alone
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
PKG_DIR = SCRIPTS.parent  # dir holding pyproject.toml + great-docs.yml
SITE = PKG_DIR / 'great-docs' / '_site'
DEST = PKG_DIR / 'site'


def site_url() -> str:
    cfg = PKG_DIR / 'great-docs.yml'
    if not cfg.is_file():
        return ''
    m = re.search(r'(?m)^\s*site_url:\s*["\']?([^"\'\n]+)', cfg.read_text(encoding='utf-8'))
    return m.group(1).strip() if m else ''


def md_title(md_file: Path, fallback: str) -> str:
    """The first ``# Heading`` of a rendered ``.md`` page."""
    if md_file.is_file():
        for line in md_file.read_text(encoding='utf-8').splitlines():
            if line.startswith('# '):
                return line[2:].strip()
    return fallback


def append_llms_sections(dest: Path, base: str) -> None:
    """Add the pages Great Docs (0.18.0) leaves out of ``llms.txt``: it lists only ``### API Reference``."""
    llms = dest / 'llms.txt'
    quarto_yml = PKG_DIR / 'great-docs' / '_quarto.yml'
    if not llms.is_file() or not quarto_yml.is_file():
        return
    text = llms.read_text(encoding='utf-8')
    if '### User Guide' in text:
        return

    qtext = quarto_yml.read_text(encoding='utf-8')
    extra: list[str] = []

    ug_match = re.search(r'(?ms)^\s*-\s+id:\s+user-guide\b(.*?)(?=^\s*-\s+id:|\Z)', qtext)
    if ug_match:
        extra.extend(['### User Guide', ''])
        for sec, title, rel in re.findall(
            r'^\s*-\s+section:\s*(.+?)\s*$|^\s*-\s+text:\s*(.+?)\s*\n\s*href:\s*(user-guide/\S+?)\.qmd\s*$',
            ug_match.group(1),
            re.MULTILINE,
        ):
            if sec:
                if extra[-1] != '':
                    extra.append('')
                extra.extend([f'#### {sec}', ''])
            else:
                extra.append(f'- [{title.strip(chr(34) + chr(39))}]({base}{rel}.html)')
        if not any('user-guide/' in line for line in extra):
            raise SystemExit('llms.txt: no User Guide pages found in _quarto.yml: has its format changed?')
        extra.append('')

    for sec_id, heading in (('language', 'Language Reference'), ('recipes', 'Recipes')):
        sec_match = re.search(
            rf'(?ms)^\s*-\s+id:\s+{sec_id}\b(.*?)(?=^\s*-\s+id:|^\s*page-footer:|\Z)',
            qtext,
        )
        if not sec_match:
            continue
        extra.extend([f'### {heading}', ''])
        for rel in re.findall(rf'href:\s*({sec_id}/\S+?)\.qmd\b', sec_match.group(1)):
            if rel.endswith('/index'):
                continue
            title = md_title(dest / f'{rel}.md', rel.rsplit('/', 1)[-1])
            extra.append(f'- [{title}]({base}{rel}.html)')
        extra.append('')

    extra.extend(
        [
            '### Agent Skill and Full Context',
            '',
            (
                f'- [Agent Skill (SKILL.md)]({base}skill.md): '
                'Compact guide, decision table, gotchas and examples for AI coding agents'
            ),
            (
                f'- [Full Documentation (llms-full.txt)]({base}llms-full.txt): '
                'Complete API reference and User Guide in a single file'
            ),
            '',
        ]
    )
    llms.write_text(text.rstrip() + '\n\n' + '\n'.join(extra), encoding='utf-8')
    print('  llms.txt: appended User Guide, Language Reference, Recipes and skill links')


def strip_link_markers(dest: Path) -> None:
    """Take ``{.gd-no-link}`` out of ``llms-full.txt``: Great Docs (0.18.0) copies the guide there as written."""
    full = dest / 'llms-full.txt'
    if full.is_file():
        full.write_text(full.read_text(encoding='utf-8').replace('{.gd-no-link}', ''), encoding='utf-8')


def postprocess(dest: Path) -> None:
    """Finish the mirrored site: ``llms.txt`` and ``llms-full.txt``, and redirects from old addresses."""
    append_llms_sections(dest, site_url())
    strip_link_markers(dest)

    # Published links use the names Great Docs gave a class's member pages up to 0.13,
    # `PageTemplate.render.html`; they are now `chameleon_rs.PageTemplate.render.html`.
    redirects = 0
    for page in (dest / 'reference').glob('chameleon_rs.*.html'):
        old = page.with_name(page.name.removeprefix('chameleon_rs.'))
        if old.exists():
            continue
        old.write_text(
            f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><title>Moved</title>\n'
            f'<link rel="canonical" href="{site_url()}reference/{page.name}">\n'
            f'<meta http-equiv="refresh" content="0; url={page.name}">\n'
            f'</head><body><p>This page is now <a href="{page.name}">{page.name}</a>.</p></body></html>\n',
            encoding='utf-8',
        )
        redirects += 1
    print(f'  reference: {redirects} redirects from old addresses')


def main() -> int:
    parser = argparse.ArgumentParser(description='Builds the documentation site into site/.')
    parser.add_argument('--check', action='store_true', help='only build it; leave site/ as it is')
    check_only = parser.parse_args().check
    # Great Docs runs in its own environment: it reads the package's source without importing it
    # (`dynamic: false`). The pages' examples run on this interpreter.
    env = {**os.environ, 'QUARTO_PYTHON': sys.executable}
    build = ['uvx', '--from', 'great-docs@latest', 'python', str(SCRIPTS / 'great_docs_build.py')]
    # Great Docs (0.18.0) refuses to overwrite a site it finds no ownership marker in, such as its own last one here.
    shutil.rmtree(SITE, ignore_errors=True)
    if subprocess.run(build, cwd=PKG_DIR, env=env, check=False).returncode != 0:
        return 1

    # A guide page too: a later Great Docs that ignored docs-source/ would still build the API reference.
    if not (SITE / 'user-guide' / 'getting-started.html').is_file():
        print(f'build output missing, or without the pages of docs-source/: {SITE}', file=sys.stderr)
        return 1

    # Great Docs (0.18.0) still reports success without these. It happened when the extension was built only for
    # another Python than the one Great Docs runs on; some API descriptions were missing from the pages too.
    missing = [name for name in ('llms.txt', 'llms-full.txt') if not (SITE / name).is_file()]
    if missing:
        print(
            f'build output without {" and ".join(missing)}: {SITE}\n'
            f'Is chameleon_rs built for the Python that Great Docs runs on? This one is {sys.version.split()[0]}; '
            '`uvx --from great-docs@latest python -V` prints the other.',
            file=sys.stderr,
        )
        return 1

    if check_only:
        print(f'Built {SITE}; site/ left as it is')
        return 0

    if DEST.exists():
        shutil.rmtree(DEST)
    shutil.copytree(SITE, DEST)
    postprocess(DEST)
    print(f'Mirrored -> {DEST} ({sum(1 for p in DEST.rglob("*") if p.is_file())} files)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
