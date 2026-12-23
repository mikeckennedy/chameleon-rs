# flask.template()

Decorates a Flask or Quart view (sync or async) to render a template with what it returns: bare (`@template`), `@template()` or `@template('home/index.pt', content_type=..., status_code=...)`. See the module docs.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/flask.py#L372-L407)

``` python
flask.template(
    template_file: Callable[P, Coroutine[Any, Any, Any]],
    /,
) -> Callable[P, Coroutine[Any, Any, flask.Response]]
flask.template(
    template_file: Callable[P, Any],
    /,
) -> Callable[P, flask.Response]
flask.template(
    template_file: Optional[str] = None,
    content_type: str = "text/html",
    status_code: int = 200,
    mimetype: Optional[str] = None,
    concurrent: Optional[bool] = None,
    offload: bool = False,
) -> TemplateDecorator
```

`concurrent=True` (async views): native partials called with an awaitable argument render concurrently ([PageTemplate](../reference/PageTemplate.md#chameleon_rs.PageTemplate)'s [concurrent](../reference/concurrent.md#chameleon_rs.concurrent) setting, for this view; `False` turns a template's setting off, `None`, the default, keeps it). `offload=True` (async views, experimental): the page renders in a worker thread (`render_async(offload=True)`). Both apply to `async def` views only: a sync view renders with `render` and ignores them.

Typing: the decorated view is typed as returning `flask.Response` (a coroutine of one for an `async def` view). A response the view returns itself passes through unchanged, so with Quart (or a bare werkzeug response) the object is that framework's response, not a `flask.Response`. A view counts as async when it is an `async def` function (`inspect.iscoroutinefunction`); type checkers go by its return type, so a plain function returning a coroutine is typed as async but runs as a sync view.
