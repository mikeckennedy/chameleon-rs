# API Reference

The public API of chameleon-rs. It mirrors Chameleon's (PageTemplate, PageTemplateFile, PageTemplateLoader, …), plus async rendering, built-in partials, process-wide configuration (including Markdown) and the Flask/Quart, FastAPI, Starlette, Robyn and Litestar integrations.

## Templates

Compile and render templates from strings, files and folders.

[PageTemplate](PageTemplate.md#chameleon_rs.PageTemplate)  
Constructor for the page template language, rendered by the Rust VM.

[PageTemplateFile](PageTemplateFile.md#chameleon_rs.PageTemplateFile)  
File-based page template loaded from `filename` when first used.

[PageTextTemplate](PageTextTemplate.md#chameleon_rs.PageTextTemplate)  
Text-based template class: only `${...}` interpolation, no markup, nothing escaped.

[PageTextTemplateFile](PageTextTemplateFile.md#chameleon_rs.PageTextTemplateFile)  
File-based text template whose `render()` returns `bytes` (UTF-8 by default).

[PageTemplateLoader](PageTemplateLoader.md#chameleon_rs.PageTemplateLoader)  
Loads and caches page templates from one or more directories by filename (`loader['page.pt']`).

## Configuration

Process-wide settings for templates loaded by name, partials and Markdown.

[configure()](configure.md#chameleon_rs.configure)  
Configures chameleon-rs for the whole process (partials, framework integrations, and Markdown).

[core_version()](core_version.md#chameleon_rs.core_version)  
Version of the Rust core, for bug reports and for checking which build is loaded.

## Async

Opt-in concurrency for render_async. See also PageTemplate.render_async.

[concurrent()](concurrent.md#chameleon_rs.concurrent)  
Marks an async helper so that an asynchronous render awaits its calls concurrently (see the module docs).

## Partials

Render one template inside another. Also chameleon_partials' API.

[render_partial](render_partial.md#chameleon_rs.render_partial)  

[partials.register_extensions()](partials.register_extensions.md#chameleon_rs.partials.register_extensions)  
chameleon_partials' setup call: configures the folder [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) uses (only that; [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure) also configures the framework integrations). A second call is ignored unless `cache_init` is false. Raises [PartialsException](../reference/partials.PartialsException.md#chameleon_rs.partials.PartialsException) for a missing folder.

[partials.extend_model()](partials.extend_model.md#chameleon_rs.partials.extend_model)  
Adds [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) to a view model (chameleon_partials' helper; not needed with the built-in, which every template has). Returns the model (a new dict for `None`).

[partials.clear()](partials.clear.md#chameleon_rs.partials.clear)  
Forgets the folder partials use, for tests.

[partials.PartialRenderer](partials.PartialRenderer.md#chameleon_rs.partials.PartialRenderer)  
Renders a partial template by path and returns an [HTML](../reference/partials.HTML.md#chameleon_rs.partials.HTML) object.

[partials.HTML](partials.HTML.md#chameleon_rs.partials.HTML)  
Rendered markup, as [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) returns it from Python: `__html__` gives the text (`html_text`), so a template inserts it without escaping.

[partials.PartialsException](partials.PartialsException.md#chameleon_rs.partials.PartialsException)  
Raised when partials are configured or used incorrectly: registering a folder that does not exist, or rendering a partial from Python before any folder is configured. Errors from the templates themselves (`ValueError` for a missing file) propagate unchanged.

## Flask and Quart

chameleon-flask's API, built in. Imports Flask only when imported itself.

[flask.configure()](flask.configure.md#chameleon_rs.flask.configure)  
Configures where templates live and how they load: for the whole process (the same as [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure): for views and for [render_partial](../reference/render_partial.md#chameleon_rs.render_partial)), or, with `app`, for that Flask app's views only (stored in `app.extensions['chameleon_rs']`). Settings left out keep their current values.

[flask.global_init()](flask.global_init.md#chameleon_rs.flask.global_init)  
chameleon-flask's setup call: configures the views' templates only (partials keep their own folder, from [register_extensions](../reference/partials.register_extensions.md#chameleon_rs.partials.register_extensions)). With `cache_init` (the default) a call after the views' folder is configured does nothing. `app`: check that app's views before its first request, as `configure(app=...)` does (the settings stay process-wide; `check_order=False` turns the check off).

[flask.template()](flask.template.md#chameleon_rs.flask.template)  
Decorates a Flask or Quart view (sync or async) to render a template with what it returns: bare (`@template`), `@template()` or `@template('home/index.pt', content_type=..., status_code=...)`. See the module docs.

[flask.render()](flask.render.md#chameleon_rs.flask.render)  
Renders a template (path relative to the template folder) to a `str`.

[flask.response()](flask.response.md#chameleon_rs.flask.response)  
Renders a template to a `flask.Response`. (Unlike `@template`, `mimetype` is not a keyword here: as in chameleon-flask, every other keyword is the model.)

[flask.not_found()](flask.not_found.md#chameleon_rs.flask.not_found)  
Ends the current `@template` view with a 404 page: `template_file` (`errors/404.pt` by default; `four04template_file=` is chameleon-flask's name for it) rendered with `template_data`, as `text/html`.

[flask.error()](flask.error.md#chameleon_rs.flask.error)  
Ends the current `@template` view with an error page: `template_file` rendered with `template_data` and `status_code`, as `text/html`.

[flask.clear()](flask.clear.md#chameleon_rs.flask.clear)  
Forgets the views' process-wide configuration, so a later [configure()](../reference/configure.md#chameleon_rs.configure) / `global_init()` starts afresh. Mostly useful in tests.

[flask.check_views()](flask.check_views.md#chameleon_rs.flask.check_views)  
Raises [chameleon_rs.web.DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError) if a route of `app` (blueprints included) calls a view that `@template` wrapped after the route registered it. Runs by itself before the app's first request, for an app given to `configure(app=...)`.

## FastAPI

fastapi-chameleon's API, built in. Imports FastAPI only when imported itself.

[fastapi.configure()](fastapi.configure.md#chameleon_rs.fastapi.configure)  
Configures where templates live and how they load, for the whole process (the same as [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure): for views and for [render_partial](../reference/render_partial.md#chameleon_rs.render_partial)). Settings left out keep their current values.

[fastapi.global_init()](fastapi.global_init.md#chameleon_rs.fastapi.global_init)  
fastapi-chameleon's setup call: configures the views' templates only (partials keep their own folder, from [register_extensions](../reference/partials.register_extensions.md#chameleon_rs.partials.register_extensions)). With `cache_init` (the default) a call after the views' folder is configured does nothing. `app`: check that app's views when it starts, as `configure(app=...)` does (`check_order=False` turns the check off).

[fastapi.template()](fastapi.template.md#chameleon_rs.fastapi.template)  
Decorates a FastAPI view (sync or async) to render a template with what it returns: bare (`@template`), `@template()` or `@template('home/index.pt', mimetype=..., status_code=...)`. Place it below the route decorator. See the module docs.

[fastapi.render()](fastapi.render.md#chameleon_rs.fastapi.render)  
Renders a template (path relative to the template folder) to a `str`.

[fastapi.render_async()](fastapi.render_async.md#chameleon_rs.fastapi.render_async)  
`render` as a coroutine: the template's `render_async`, which awaits awaitable values where the template uses them (see [PageTemplate.render_async](../reference/chameleon_rs.PageTemplate.render_async.md)).

[fastapi.response()](fastapi.response.md#chameleon_rs.fastapi.response)  
Renders a template to a `fastapi.Response`. (As in fastapi-chameleon, every keyword but `mimetype` and `status_code` is the model.)

[fastapi.response_async()](fastapi.response_async.md#chameleon_rs.fastapi.response_async)  
`response` as a coroutine, rendering with `render_async`.

[fastapi.not_found()](fastapi.not_found.md#chameleon_rs.fastapi.not_found)  
Ends the current `@template` view with a 404 page: `template_file` (`errors/404.pt` by default; `four04template_file=` is fastapi-chameleon's name for it) rendered with `template_data`, as `text/html`.

[fastapi.error()](fastapi.error.md#chameleon_rs.fastapi.error)  
Ends the current `@template` view with an error page: `template_file` rendered with `template_data` and `status_code`, as `text/html`.

[fastapi.generic_error()](fastapi.generic_error.md#chameleon_rs.fastapi.generic_error)  
fastapi-chameleon's name and signature for `error()`.

[fastapi.clear()](fastapi.clear.md#chameleon_rs.fastapi.clear)  
Forgets the views' process-wide configuration, so a later [configure()](../reference/configure.md#chameleon_rs.configure) / `global_init()` starts afresh. Mostly useful in tests.

[fastapi.check_views()](fastapi.check_views.md#chameleon_rs.fastapi.check_views)  
Raises [chameleon_rs.web.DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError) if a route of `app` (sub-routers and mounted apps included) calls a view that `@template` wrapped after the route registered it. Runs by itself when the app starts, for an app given to `configure(app=...)`.

## Starlette

Jinja2Templates' API for chameleon-rs, and the decorator API. Imports Starlette only when imported itself.

[starlette.Templates](starlette.Templates.md#chameleon_rs.starlette.Templates)  
Starlette's `Jinja2Templates` for chameleon-rs templates.

[starlette.configure()](starlette.configure.md#chameleon_rs.starlette.configure)  
Configures where templates live and how they load, for the whole process (the same as [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure): for views, [Templates()](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates) without a directory and [render_partial](../reference/render_partial.md#chameleon_rs.render_partial)). Settings left out keep their current values.

[starlette.global_init()](starlette.global_init.md#chameleon_rs.starlette.global_init)  
fastapi-chameleon's setup call, for Starlette: configures the views' templates only (partials keep their own folder). With `cache_init` (the default) a call after the views' folder is configured does nothing. `app`: check that app's views when it starts, as `configure(app=...)` does.

[starlette.template()](starlette.template.md#chameleon_rs.starlette.template)  
Decorates a Starlette endpoint (a function, or a method of an `HTTPEndpoint` class; sync or async) to render a template with what it returns: bare (`@template`), `@template()` or `@template('home/index.pt', content_type=..., status_code=...)`. The template also gets `request` and `url_for`. See the module docs.

[starlette.render()](starlette.render.md#chameleon_rs.starlette.render)  
Renders a template (path relative to the template folder) to a `str`.

[starlette.render_async()](starlette.render_async.md#chameleon_rs.starlette.render_async)  
`render` as a coroutine: the template's `render_async`, which awaits awaitable values where the template uses them (see [PageTemplate.render_async](../reference/chameleon_rs.PageTemplate.render_async.md)).

[starlette.response()](starlette.response.md#chameleon_rs.starlette.response)  
Renders a template to an `HTMLResponse` (every keyword but `content_type` and `status_code` is the model).

[starlette.response_async()](starlette.response_async.md#chameleon_rs.starlette.response_async)  
`response` as a coroutine, rendering with `render_async`.

[starlette.not_found()](starlette.not_found.md#chameleon_rs.starlette.not_found)  
Ends the current `@template` endpoint with a 404 page: `template_file` rendered with `template_data`, as `text/html`.

[starlette.error()](starlette.error.md#chameleon_rs.starlette.error)  
Ends the current `@template` endpoint with an error page: `template_file` rendered with `template_data` and `status_code`, as `text/html`.

[starlette.generic_error()](starlette.generic_error.md#chameleon_rs.starlette.generic_error)  
fastapi-chameleon's name and signature for `error()`.

[starlette.clear()](starlette.clear.md#chameleon_rs.starlette.clear)  
Forgets the views' process-wide configuration, so a later [configure()](../reference/configure.md#chameleon_rs.configure) / `global_init()` starts afresh. Mostly useful in tests.

[starlette.check_views()](starlette.check_views.md#chameleon_rs.starlette.check_views)  
Raises [chameleon_rs.web.DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError) if a route of `app` (a Starlette app or a `Router`; mounted apps, `Host` and `HTTPEndpoint` classes included) calls a view that `@template` wrapped after the route registered it. Runs by itself when the app starts, for an app given to `configure(app=...)`.

## Robyn

chameleon-robyn's API, built in. Imports Robyn only when imported itself.

[robyn.configure()](robyn.configure.md#chameleon_rs.robyn.configure)  
Configures where templates live and how they load, for the whole process (the same as [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure): for handlers and for [render_partial](../reference/render_partial.md#chameleon_rs.render_partial)). Settings left out keep their current values.

[robyn.global_init()](robyn.global_init.md#chameleon_rs.robyn.global_init)  
chameleon-robyn's setup call: configures the handlers' templates only (partials keep their own folder, from [register_extensions](../reference/partials.register_extensions.md#chameleon_rs.partials.register_extensions)). With `cache_init` (the default) a call after the handlers' folder is configured does nothing. `restricted_namespace=False` allows attributes such as Alpine.js's `@click`. `app`: check that app's handlers when it starts, as `configure(app=...)` does (`check_order=False` turns the check off).

[robyn.template()](robyn.template.md#chameleon_rs.robyn.template)  
Decorates a Robyn route handler (sync or async) to render a template with what it returns: bare (`@template`), `@template()` or `@template('home/index.pt', content_type=..., status_code=...)`. Place it below the route decorator. See the module docs.

[robyn.render()](robyn.render.md#chameleon_rs.robyn.render)  
Renders a template (path relative to the template folder) to a `str` (no response): for emails, middleware, error handlers.

[robyn.render_async()](robyn.render_async.md#chameleon_rs.robyn.render_async)  
`render` as a coroutine: the template's `render_async`, which awaits awaitable values where the template uses them (see [PageTemplate.render_async](../reference/chameleon_rs.PageTemplate.render_async.md)).

[robyn.response()](robyn.response.md#chameleon_rs.robyn.response)  
Renders a template into a `robyn.Response` with `Content-Type: {content_type}; charset=utf-8`. (As in chameleon-robyn, every other keyword is the model.)

[robyn.response_async()](robyn.response_async.md#chameleon_rs.robyn.response_async)  
`response` as a coroutine, rendering with `render_async`.

[robyn.not_found()](robyn.not_found.md#chameleon_rs.robyn.not_found)  
Ends the current `@template` handler with a 404 page: `template_file` (`errors/404.pt` by default; `four04template_file=` is chameleon-robyn's name for it) rendered as `text/html` with `message` (`'The URL resulted in a 404 response.'`) and `template_data`.

[robyn.error()](robyn.error.md#chameleon_rs.robyn.error)  
Ends the current `@template` handler with an error page: `template_file` rendered as `text/html` with `message` (`'The URL resulted in an error.'`), `template_data` and `status_code`.

[robyn.generic_error()](robyn.generic_error.md#chameleon_rs.robyn.generic_error)  
fastapi-chameleon's name and signature for `error()`.

[robyn.clear()](robyn.clear.md#chameleon_rs.robyn.clear)  
Forgets the handlers' process-wide configuration, so a later [configure()](../reference/configure.md#chameleon_rs.configure) / `global_init()` starts afresh. Mostly useful in tests.

[robyn.check_views()](robyn.check_views.md#chameleon_rs.robyn.check_views)  
Raises [chameleon_rs.web.DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError) if a route of `app` (a Robyn app, with the routes of the SubRouters it includes, or a SubRouter) calls a handler that `@template` wrapped after the route registered it. Runs by itself when the app starts, for an app given to `configure(app=...)`.

[robyn.ChameleonTemplate](robyn.ChameleonTemplate.md#chameleon_rs.robyn.ChameleonTemplate)  
Chameleon templates through Robyn's `TemplateInterface`, as its `JinjaTemplate`: owns its own loader and needs no `global_init()`.

## Litestar

Litestar's template engine interface for chameleon-rs, and the decorator API. Imports Litestar only when imported itself.

[litestar.ChameleonEngine](litestar.ChameleonEngine.md#chameleon_rs.litestar.ChameleonEngine)  
Litestar's `TemplateEngineProtocol` for chameleon-rs templates: `TemplateConfig(engine=ChameleonEngine, directory='templates')`.

[litestar.ChameleonTemplate](litestar.ChameleonTemplate.md#chameleon_rs.litestar.ChameleonTemplate)  
A page template as Litestar's `TemplateProtocol`: `render(**context)` renders it with the engine's template callables bound to the context.

[litestar.Template](litestar.Template.md#chameleon_rs.litestar.Template)  
Litestar's [Template](../reference/litestar.Template.md#chameleon_rs.litestar.Template) response, served as `text/html` when Litestar cannot guess the media type from the template's name (`.pt`, which Litestar serves as `text/plain`). An explicit `media_type` (here or on the route handler) wins, and names Litestar can guess (`.html`, `.xml`, `.txt`) keep their type.

[litestar.configure()](litestar.configure.md#chameleon_rs.litestar.configure)  
Configures where templates live and how they load, for the whole process (the same as [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure): for handlers, [ChameleonEngine()](../reference/litestar.ChameleonEngine.md#chameleon_rs.litestar.ChameleonEngine) without a directory and [render_partial](../reference/render_partial.md#chameleon_rs.render_partial)). Settings left out keep their current values.

[litestar.global_init()](litestar.global_init.md#chameleon_rs.litestar.global_init)  
The other integrations' setup call, for Litestar: configures the handlers' templates only (partials keep their own folder). With `cache_init` (the default) a call after the handlers' folder is configured does nothing. `app`: check that app's handlers when it starts, as `configure(app=...)` does.

[litestar.template()](litestar.template-function.md#chameleon_rs.litestar.template)  
Decorates a Litestar route handler function (sync or async; a `Controller` method too) to render a template with what it returns: bare (`@template`), `@template()` or `@template('home/index.pt', content_type=..., status_code=...)`. Place it below the route decorator. `status_code=None` (the default): the route's, as for any Litestar response without one (200, 201 for `@post`, or `@get(..., status_code=...)`). The template also gets `request`, `csrf_input`, `url_for`, `csrf_token` and `url_for_static_asset`. See the module docs.

[litestar.render()](litestar.render.md#chameleon_rs.litestar.render)  
Renders a template (path relative to the template folder) to a `str`.

[litestar.render_async()](litestar.render_async.md#chameleon_rs.litestar.render_async)  
`render` as a coroutine: the template's `render_async`, which awaits awaitable values where the template uses them (see [PageTemplate.render_async](../reference/chameleon_rs.PageTemplate.render_async.md)).

[litestar.response()](litestar.response.md#chameleon_rs.litestar.response)  
Renders a template into a `litestar.Response` (every keyword but `content_type` and `status_code` is the model). `status_code=None`: the route's (200, 201 for `@post`).

[litestar.response_async()](litestar.response_async.md#chameleon_rs.litestar.response_async)  
`response` as a coroutine, rendering with `render_async`.

[litestar.not_found()](litestar.not_found.md#chameleon_rs.litestar.not_found)  
Ends the current `@template` handler with a 404 page: `template_file` rendered with `template_data`, as `text/html`.

[litestar.error()](litestar.error.md#chameleon_rs.litestar.error)  
Ends the current `@template` handler with an error page: `template_file` rendered with `template_data` and `status_code`, as `text/html`.

[litestar.generic_error()](litestar.generic_error.md#chameleon_rs.litestar.generic_error)  
fastapi-chameleon's name and signature for `error()`.

[litestar.clear()](litestar.clear.md#chameleon_rs.litestar.clear)  
Forgets the handlers' process-wide configuration, so a later [configure()](../reference/configure.md#chameleon_rs.configure) / `global_init()` starts afresh. Mostly useful in tests.

[litestar.check_views()](litestar.check_views.md#chameleon_rs.litestar.check_views)  
Raises [chameleon_rs.web.DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError) if a route of `app` (a Litestar app or a `Router`, controllers included) calls a handler function that `@template` wrapped without going through the wrapper. Runs by itself when the app starts, for an app given to `configure(app=...)`.

## Errors and web helpers

Exceptions, and the pieces shared by the framework integrations.

[TemplateError](TemplateError.md#chameleon_rs.TemplateError)  
Base class for compile-time template errors (`ParseError`, `CompilationError`, `ExpressionError`).

[web.TemplateError](web.TemplateError.md#chameleon_rs.web.TemplateError)  
A template integration was configured or used incorrectly: no template folder configured, a folder that does not exist, a view returning something that is not a model or a response. (Not a template compile error: that is [chameleon_rs.TemplateError](../reference/TemplateError.md#chameleon_rs.TemplateError).)

[web.ErrorPage](web.ErrorPage.md#chameleon_rs.web.ErrorPage)  
Raised inside a decorated view to answer with an error page: the decorator renders `template_file` with `template_data` and `status_code`.

[web.NotFound](web.NotFound.md#chameleon_rs.web.NotFound)  
Raised by `not_found()`: the decorator renders `template_file` (`errors/404.pt` by default) with status 404.

[web.TemplateNotFound](web.TemplateNotFound.md#chameleon_rs.web.TemplateNotFound)  
No template of that name, or a name reaching outside the template folder: raised by [chameleon_rs.starlette.Templates](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates) (the `Jinja2Templates` drop-in) and [chameleon_rs.robyn.ChameleonTemplate](../reference/robyn.ChameleonTemplate.md#chameleon_rs.robyn.ChameleonTemplate) (the `JinjaTemplate` drop-in), with the message `Template not found: {name}.`; code moving from Jinja catches it where it caught `jinja2.TemplateNotFound`. A `ValueError` (as Chameleon's loader raises) and a `LookupError`. [PageTemplateLoader](../reference/PageTemplateLoader.md#chameleon_rs.PageTemplateLoader) and the other integrations raise Chameleon's plain `ValueError`, unchanged.

[web.DecoratorOrderError](web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError)  
A view was registered with its framework before `@template` wrapped it (`@template` written above `@app.get` / `@app.route` / `@router.get`), so the route calls the bare view and the template never renders. Raised when the app starts (or on its first request), for apps given to `configure(app=...)` or `global_init(..., app=...)`, and by `check_views(app)`.

[web.model_of()](web.model_of.md#chameleon_rs.web.model_of)  
The template model a view returned: a `dict` as is; any other `Mapping` as a `dict`; a dataclass instance as its fields (shallow: field values are not converted); an object with a callable `model_dump()` (Pydantic, duck-typed) as what it returns. `None` for anything else.

## Compatibility

Make `import chameleon` resolve to chameleon-rs, or check both engines side by side.

[compat.install()](compat.install.md#chameleon_rs.compat.install)  
Makes `import chameleon` (and its submodules) resolve to chameleon-rs and, with `integrations` (the default), `import chameleon_partials` / `import chameleon_flask` / `import fastapi_chameleon` / `import chameleon_robyn` to the built-ins (see the module docs). Modules already imported under these names are replaced, with a `RuntimeWarning` naming them (code that imported them keeps its references). Idempotent; returns the module now known as [chameleon](../reference/shadow.ShadowDifference.md#chameleon_rs.shadow.ShadowDifference.chameleon).

[shadow.install()](shadow.install.md#chameleon_rs.shadow.install)  
Starts shadow mode: from now on, a `sample_rate` share of the outermost renders of stock Chameleon page templates also renders with chameleon-rs (doubling their latency: keep it well below 1 on real traffic), and the application gets the outcome (output or exception) of the `serve` engine. Differences go to `report` (default: a capped warning on the `chameleon_rs.shadow` logger, once per distinct difference per `log_interval` seconds). Calling it again replaces the settings.

[shadow.uninstall()](shadow.uninstall.md#chameleon_rs.shadow.uninstall)  
Stops shadow mode, restoring stock Chameleon's `render` methods.

[shadow.ShadowDifference](shadow.ShadowDifference.md#chameleon_rs.shadow.ShadowDifference)  
One render whose outcome differs between the engines.
