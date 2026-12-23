# litestar.ChameleonTemplate

A page template as Litestar's `TemplateProtocol`: `render(**context)` renders it with the engine's template callables bound to the context.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L173-L193)

``` python
litestar.ChameleonTemplate(
    template,
    template_callables,
)
```

## Methods

| Name | Description |
|----|----|
| [render()](#chameleon_rs.litestar.ChameleonTemplate.render) | The page, rendered with `kwargs` as the context (Litestar passes no positional arguments). |
| [render_async()](#chameleon_rs.litestar.ChameleonTemplate.render_async) | `render` as a coroutine: the template's `render_async` (awaitable values are awaited where the template uses them). Litestar's [Template](../reference/litestar.Template.md#chameleon_rs.litestar.Template) response never calls it; it is for code rendering a template itself. |

### render()

The page, rendered with `kwargs` as the context (Litestar passes no positional arguments).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L181-L187)

``` python
render(
    *args,
    **kwargs,
)
```

### render_async()

`render` as a coroutine: the template's `render_async` (awaitable values are awaited where the template uses them). Litestar's [Template](../reference/litestar.Template.md#chameleon_rs.litestar.Template) response never calls it; it is for code rendering a template itself.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L189-L193)

``` python
render_async(**kwargs)
```
