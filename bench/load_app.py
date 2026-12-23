"""
The app `load.py` puts under load: a Quart site with an app-shaped page, served by Granian the way
the sites we know run it (one thread, asyncio). `ENGINE=chameleon` renders with stock Chameleon,
chameleon-flask and chameleon_partials instead, for reference.
"""

import asyncio
import os
import resource
import sys
from typing import Any

import quart
from bench_page import TEMPLATES, make_model
from bench_render import make_videos

STOCK = os.environ.get('ENGINE') == 'chameleon'
if STOCK:
    import chameleon_flask as chameleon  # ty: ignore[unresolved-import]
    import chameleon_partials
    from chameleon_partials import render_partial

    chameleon_partials.register_extensions(str(TEMPLATES))
    chameleon.global_init(str(TEMPLATES))
    EXTRA: dict[str, Any] = {'render_partial': render_partial}
else:
    import chameleon_rs
    import chameleon_rs.flask as chameleon
    from chameleon_rs import render_partial

    chameleon_rs.configure(template_folder=str(TEMPLATES))
    EXTRA = {}

app = quart.Quart(__name__)
MODEL = make_model(50) | EXTRA
VIDEOS = make_videos(50)


async def query(value: Any) -> Any:
    await asyncio.sleep(0.002)  # a database, say
    return value


@app.get('/page')
@chameleon.template('app/episodes_partials.pt')
async def page() -> Any:
    return dict(MODEL)


@app.get('/awaited')
@chameleon.template('home/listing_inline.pt')
async def awaited() -> Any:
    # Stock Chameleon's view loads its data; ours may leave that to the template.
    return {'videos': await query(VIDEOS) if STOCK else query(VIDEOS), **EXTRA}


@app.get('/sync')
@chameleon.template('app/episodes_inline.pt')
def sync() -> Any:
    return dict(MODEL)  # Quart runs it on a worker thread


@app.get('/fragment/<int:n>')
async def fragment(n: int) -> str:
    episode = MODEL['episodes'][n % 50]
    return render_partial('app/_episode_card.pt', ep=episode, format_date=MODEL['format_date']).html_text


@app.get('/error')
@chameleon.template('app/episodes_partials.pt')
async def error() -> Any:
    return {**MODEL, 'episodes': [None]}  # fails deep in the page: a 500, and an error to format


@app.get('/memory')
async def memory() -> dict[str, Any]:
    import chameleon_rs

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        'kib': peak // (1024 if sys.platform == 'darwin' else 1),
        'pid': os.getpid(),
        'build': chameleon_rs.__file__,
    }
