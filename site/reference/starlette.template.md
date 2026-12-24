# starlette.template()

Decorates a Starlette endpoint (a function, or a method of an `HTTPEndpoint` class; sync or async) to render a template with what it returns: bare (`@template`), `@template()` or `@template('home/index.pt', content_type=..., status_code=...)`. The template also gets `request` and `url_for`. See the module docs.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L607-L636)

``` python
starlette.template(
    template_file: Callable[P, Coroutine[Any, Any, Any]],
    /,
) -> Callable[P, Coroutine[Any, Any, starlette.responses.Response]]
starlette.template(
    template_file: Callable[P, Any],
    /,
) -> Callable[P, starlette.responses.Response]
starlette.template(
    template_file: Optional[str] = None,
    content_type: str = "text/html",
    status_code: int = 200,
    mimetype: Optional[str] = None,
    concurrent: Optional[bool] = None,
    offload: bool = False,
) -> TemplateDecorator
```

`concurrent=True` (async endpoints): native partials called with an awaitable argument render concurrently (`None`, the default, keeps the template's setting). `offload=True` (async endpoints, experimental): the page renders in a worker thread.

Typing: the decorated endpoint keeps its parameters and is typed as returning a Starlette `Response` (a coroutine of one for an `async def` endpoint).
