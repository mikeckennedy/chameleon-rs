"""Runs Great Docs on the sources in docs-source/.

Great Docs reads them from beside great-docs.yml, at the repo root. This points only its source directory
at docs-source/, so the published addresses and the build directory (great-docs/) stay where they were.
diskcache-oxide does the same.

build_docs.py runs this in Great Docs' own environment:
`uvx --from great-docs@latest python scripts/great_docs_build.py`.
"""

import dataclasses
from pathlib import Path

from great_docs.core import GreatDocs

ROOT = Path(__file__).resolve().parent.parent

docs = GreatDocs(project_path=ROOT)
docs.layout = dataclasses.replace(docs.layout, source_dir=ROOT / 'docs-source')
docs.build()
