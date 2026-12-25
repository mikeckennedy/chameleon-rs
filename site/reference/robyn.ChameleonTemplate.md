# robyn.ChameleonTemplate

Chameleon templates through Robyn's `TemplateInterface`, as its `JinjaTemplate`: owns its own loader and needs no `global_init()`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/robyn.py#L592-L640)

``` python
robyn.ChameleonTemplate(
    directory,
    auto_reload=False,
    encoding="utf-8",
    restricted_namespace=True,
    strict_names=None,
)
```

`directory`: the template folder. `auto_reload`: recompile a template when its file changes (development). `encoding`: the output encoding. `restricted_namespace=False` allows Alpine.js/htmx-style attributes (`@click`, `:class`). `strict_names`: whether `load:` in the templates finds only files in the directory (`None`: `CHAMELEON_STRICT_NAMES`, else yes).

## Methods

| Name | Description |
|----|----|
| [render_template()](#chameleon_rs.robyn.ChameleonTemplate.render_template) | Renders `template_name` (relative to the directory) with `kwargs` as its model into a 200 `robyn.Response` (`text/html; charset=utf-8`). A name that could reach outside the directory raises [TemplateNotFound](../reference/web.TemplateNotFound.md#chameleon_rs.web.TemplateNotFound), as Robyn's `JinjaTemplate` refuses one. |
| [render_template_async()](#chameleon_rs.robyn.ChameleonTemplate.render_template_async) | [render_template](../reference/robyn.ChameleonTemplate.md#chameleon_rs.robyn.ChameleonTemplate.render_template) as a coroutine, rendering with `render_async` (awaitable values are awaited where the template uses them, without blocking the event loop). |

### render_template()

Renders `template_name` (relative to the directory) with `kwargs` as its model into a 200 `robyn.Response` (`text/html; charset=utf-8`). A name that could reach outside the directory raises [TemplateNotFound](../reference/web.TemplateNotFound.md#chameleon_rs.web.TemplateNotFound), as Robyn's `JinjaTemplate` refuses one.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/robyn.py#L613-L621)

``` python
render_template(
    template_name,
    **kwargs,
)
```

### render_template_async()

[render_template](../reference/robyn.ChameleonTemplate.md#chameleon_rs.robyn.ChameleonTemplate.render_template) as a coroutine, rendering with `render_async` (awaitable values are awaited where the template uses them, without blocking the event loop).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/robyn.py#L634-L640)

``` python
render_template_async(
    template_name,
    **kwargs,
)
```
