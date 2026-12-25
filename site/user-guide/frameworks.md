# Web frameworks

chameleon-rs works with the Python web frameworks you're likely to use, with nothing extra to install. Each integration is a module of chameleon-rs that imports its framework only when you import it, and uses the version your app already has.

| Framework | Use | It replaces | Guide |
|----|----|----|----|
| Flask, Quart | `chameleon_rs.flask` | chameleon-flask | [Flask and Quart](flask.md) |
| FastAPI | `chameleon_rs.fastapi` | fastapi-chameleon | [FastAPI](fastapi.md) |
| Starlette | `chameleon_rs.starlette` | Starlette's `Jinja2Templates` | [Starlette](starlette.md) |
| Robyn | `chameleon_rs.robyn` | chameleon-robyn | [Robyn](robyn.md) |
| Litestar | `chameleon_rs.litestar` | Litestar's Jinja engine, litestar-chameleon | [Litestar](litestar.md) |
| Pyramid | pyramid_chameleon, unchanged | (runs through [compat.install()](../reference/compat.install.md#chameleon_rs.compat.install)) | [Pyramid](pyramid.md) |

Already using one of the libraries in the third column? [chameleon_rs.compat.install()](../reference/compat.install.md#chameleon_rs.compat.install) makes its import give the built-in, so the app runs unchanged. See [Switching from Chameleon](switching-from-chameleon.md).

## The same page in each framework

Each example renders `templates/home/index.pt`:

``` html
<h1>${title}</h1>
<ul><li tal:repeat="v videos">${v}</li></ul>
```

**Flask**

``` python
import flask

import chameleon_rs.flask as chameleon

app = flask.Flask(__name__)
chameleon.configure(template_folder='templates')
chameleon.configure(app=app)   # check the decorator order


@app.get('/')
@chameleon.template('home/index.pt')
def index():
    return {'title': 'Latest videos', 'videos': ['intro', 'partials']}
```

**Quart**

``` python
import quart

import chameleon_rs.flask as chameleon

app = quart.Quart(__name__)
chameleon.configure(template_folder='templates')
chameleon.configure(app=app)   # check the decorator order


@app.get('/')
@chameleon.template('home/index.pt')
async def index():
    return {'title': 'Latest videos', 'videos': await load_videos()}
```

**FastAPI**

``` python
import fastapi

import chameleon_rs.fastapi as chameleon

app = fastapi.FastAPI()
chameleon.configure(template_folder='templates', app=app)


@app.get('/')
@chameleon.template('home/index.pt')
async def index():
    return {'title': 'Latest videos', 'videos': await load_videos()}
```

**Starlette**

``` python
from starlette.applications import Starlette
from starlette.routing import Route

from chameleon_rs.starlette import Templates

templates = Templates(directory='templates')


async def index(request):
    model = {'title': 'Latest videos', 'videos': await load_videos()}
    return await templates.TemplateResponse_async(request, 'home/index.pt', model)


app = Starlette(routes=[Route('/', index)])
```

**Robyn**

``` python
from robyn import Robyn

import chameleon_rs.robyn as chameleon

app = Robyn(__file__)
chameleon.configure(template_folder='templates', app=app)


@app.get('/')
@chameleon.template('home/index.pt')
async def index():
    return {'title': 'Latest videos', 'videos': await load_videos()}
```

**Litestar**

``` python
from litestar import Litestar, get

import chameleon_rs.litestar as chameleon


@get('/')
@chameleon.template('home/index.pt')
async def index() -> dict:
    return {'title': 'Latest videos', 'videos': await load_videos()}


app = Litestar([index])
chameleon.configure(template_folder='templates', app=app)
```

**Pyramid**

``` python
import chameleon_rs.compat

chameleon_rs.compat.install()   # first, before pyramid_chameleon is imported

from pyramid.config import Configurator
from pyramid.view import view_config


@view_config(route_name='home', renderer='templates/home/index.pt')
def index(request):
    return {'title': 'Latest videos', 'videos': ['intro', 'partials']}


def main(global_config, **settings):
    with Configurator(settings=settings) as config:
        config.include('pyramid_chameleon')
        config.add_route('home', '/')
        config.scan()
    return config.make_wsgi_app()
```

## What the integrations share

Flask, FastAPI, Starlette, Robyn and Litestar have the same decorator API, so what you learn on one carries over:

- **`configure(template_folder=..., auto_reload=..., app=app)`** sets the folder and how templates load, for the views and for [render_partial](../reference/render_partial.md#chameleon_rs.render_partial). Every call applies. Strict checks, Markdown and `partial_search` are set with [`chameleon_rs.configure()`](configuration.md), which covers every integration. In Flask and Quart, a call with both `app=` and a folder is for [that app only](flask.md#one-configuration-per-app), so give them in two calls, as above. `global_init(...)` is the original libraries' name and still works.
- **`@template('page.pt')`** renders what the view returns: a `dict`, any mapping, a dataclass or a Pydantic model. A framework response passes through unchanged, for redirects. `status_code=` and `content_type=` set the response; bare `@template` picks `{module}/{function}.html` or `.pt`.
- **`not_found()` and `error(template_file, status_code=500)`** end a view with an error page.
- **`render()` and `response()`**, with `render_async()` and `response_async()`, render without the decorator: an email body, a feed, an HTMX fragment.
- **`check_views(app)`** and **`clear()`** for tests.
- **Errors** share one base class, [chameleon_rs.web.TemplateError](../reference/web.TemplateError.md#chameleon_rs.web.TemplateError), whichever module raised them.

### Async views

An `async def` view renders with `render_async`: a model value that is awaitable is awaited where the template uses it, and the render doesn't block the event loop while it waits. A plain `def` view renders with `render()`, where the framework runs it. See [Async rendering](async.md) for the details and the opt-in concurrency settings.

### What a template gets

| Integration | Besides the model |
|----|----|
| Flask, Quart, FastAPI, Robyn | Nothing: the template gets what the view returns, as with the original libraries. Return `request` in the model if the template needs it. |
| Starlette | `request` and `url_for`, as with `Jinja2Templates`, plus its context processors with [Templates](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates). |
| Litestar | `request`, `csrf_input`, `url_for`, `csrf_token`, `url_for_static_asset` and your registered template callables. |
| Pyramid | `request`, `context`, `view` and `renderer_name`. |

Every template also has [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) built in, and `markdown:` once it's turned on. For names every page needs, such as a cache-busting helper, pass `builtins={'cache_id': fn}` to [configure()](../reference/configure.md#chameleon_rs.configure) instead of returning them from every view. See [Names in every template](configuration.md#names-in-every-template).

### Decorator order

`@template` goes below the route decorator:

``` python
@app.get('/')                   # first: the route...
@chameleon.template('page.pt')  # ...then @template
def index(): ...
```

Written the other way round, the router registers the bare view, the template never renders and the route quietly returns the view's dict as JSON. Pass `app=` to [configure()](../reference/configure.md#chameleon_rs.configure) and the mistake fails loudly with a [DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError) that names the view and the fix: when the app starts (FastAPI, Starlette, Quart, Robyn, Litestar) or on the first request (Flask, which has no startup hook). Each guide has the details.

> **Note: Templates come from the template folder**
>
> The names given to `@template`, `render()`, `response()` and the error pages load only files in the template folder, or in another one you configured. `../` is fine as long as the path ends up inside; one that leaves the folder is "not found". The same goes for `load:` paths in your templates. [render_partial()](../reference/render_partial.md#chameleon_rs.render_partial) [looks in a few more places](partials.md#how-a-path-is-found), all of them folders of your templates. To load templates from anywhere, as the original libraries do, turn [`strict_names`](security.md#template-names-from-requests) off, and then never build a name from a request. Starlette's [Templates](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates), Litestar's [ChameleonEngine](../reference/litestar.ChameleonEngine.md#chameleon_rs.litestar.ChameleonEngine) and Robyn's `ChameleonTemplate` refuse every absolute path and every name with a `..` in it, whatever the setting.
