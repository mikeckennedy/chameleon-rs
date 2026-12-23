# fastapi.template()

Decorates a FastAPI view (sync or async) to render a template with what it returns: bare (`@template`), `@template()` or `@template('home/index.pt', mimetype=..., status_code=...)`. Place it below the route decorator. See the module docs.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/fastapi.py#L281-L313)

``` python
fastapi.template(
    template_file: Callable[P, Coroutine[Any, Any, Any]],
    /,
) -> Callable[P, Coroutine[Any, Any, fastapi.Response]]
fastapi.template(
    template_file: Callable[P, Any],
    /,
) -> Callable[P, fastapi.Response]
fastapi.template(
    template_file: Optional[str] = None,
    mimetype: str = "text/html",
    status_code: int = 200,
    content_type: Optional[str] = None,
    concurrent: Optional[bool] = None,
    offload: bool = False,
) -> TemplateDecorator
```

`concurrent=True` (async views): native partials called with an awaitable argument render concurrently ([PageTemplate](../reference/PageTemplate.md#chameleon_rs.PageTemplate)'s [concurrent](../reference/concurrent.md#chameleon_rs.concurrent) setting, for this view; `False` turns a template's setting off, `None`, the default, keeps it). `offload=True` (async views, experimental): the page renders in a worker thread (`render_async(offload=True)`). Both apply to `async def` views only: a sync view renders with `render` and ignores them.

Typing: the decorated view keeps its parameters and is typed as returning `fastapi.Response` (a coroutine of one for an `async def` view); a response the view returns itself passes through unchanged.
