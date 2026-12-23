# starlette.Templates

Starlette's `Jinja2Templates` for chameleon-rs templates.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L337-L463)

``` python
starlette.Templates(
    directory=None,
    *,
    context_processors=None,
    auto_reload=None,
    restricted_namespace=None,
)
```

`directory`: the template folder (or a list of folders, searched in order). Left out, the templates come from the process-wide configuration ([chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure) / [configure](../reference/configure.md#chameleon_rs.configure) in this module), looked up at each render. `context_processors`: functions taking the request and returning a dict added to each template's context. `auto_reload` / `restricted_namespace` (with `directory`): the loader's options (`None`: Chameleon's defaults, `CHAMELEON_RELOAD` for reloading).

## Attributes

| Name | Description |
|----|----|
| [loader](#chameleon_rs.starlette.Templates.loader) | The `TemplateLoader` templates come from (the configured one when no directory was given). |

### loader

The `TemplateLoader` templates come from (the configured one when no directory was given).

`loader: TemplateLoader`

## Methods

| Name | Description |
|----|----|
| [TemplateResponse()](#chameleon_rs.starlette.Templates.TemplateResponse) | Renders a template to an HTML response (Starlette's [TemplateResponse](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates.TemplateResponse)). Renders synchronously: in an `async def` endpoint, [TemplateResponse_async](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates.TemplateResponse_async) does not block the event loop while the page renders. |
| [TemplateResponse_async()](#chameleon_rs.starlette.Templates.TemplateResponse_async) | [TemplateResponse](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates.TemplateResponse) rendering with `render_async`: awaitable values in the context are awaited where the template uses them, without blocking the event loop. `concurrent=True` fans native partials with awaitable arguments out (`None` keeps the template's setting); `offload=True` (experimental) renders in a worker thread. |
| [get_template()](#chameleon_rs.starlette.Templates.get_template) | The page template `name` (relative to the template folder). |

### TemplateResponse()

Renders a template to an HTML response (Starlette's [TemplateResponse](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates.TemplateResponse)). Renders synchronously: in an `async def` endpoint, [TemplateResponse_async](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates.TemplateResponse_async) does not block the event loop while the page renders.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L419-L437)

``` python
TemplateResponse(
    request,
    name,
    context=None,
    status_code=200,
    headers=None,
    media_type=None,
    background=None,
)
```

### TemplateResponse_async()

[TemplateResponse](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates.TemplateResponse) rendering with `render_async`: awaitable values in the context are awaited where the template uses them, without blocking the event loop. `concurrent=True` fans native partials with awaitable arguments out (`None` keeps the template's setting); `offload=True` (experimental) renders in a worker thread.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L439-L463)

``` python
TemplateResponse_async(
    request,
    name,
    context=None,
    status_code=200,
    headers=None,
    media_type=None,
    background=None,
    *,
    concurrent=None,
    offload=False,
)
```

### get_template()

The page template `name` (relative to the template folder).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L388-L401)

``` python
get_template(name)
```

Raises [chameleon_rs.web.TemplateNotFound](../reference/web.TemplateNotFound.md#chameleon_rs.web.TemplateNotFound) (a `ValueError`) if no folder has it, or if the name could reach outside the folder (absolute, `..`, a backslash, a drive letter or a package spec), as Jinja's `FileSystemLoader` refuses such names. (Only here: [PageTemplateLoader](../reference/PageTemplateLoader.md#chameleon_rs.PageTemplateLoader) and the decorator API raise Chameleon's `ValueError`.)
