# starlette.configure()

Configures where templates live and how they load, for the whole process (the same as [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure): for views, [Templates()](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates) without a directory and [render_partial](../reference/render_partial.md#chameleon_rs.render_partial)). Settings left out keep their current values.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L460-L494)

``` python
starlette.configure(
    template_folder=None,
    *,
    auto_reload=None,
    restricted_namespace=None,
    builtins=None,
    app=None,
    check_order=True,
)
```

`app`: the Starlette app checks its views when it starts (in its lifespan, or before its first request when no lifespan runs): a view its routes registered before `@template` wrapped it raises [chameleon_rs.web.DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError). Mounted apps and routers, `Host` and `HTTPEndpoint` classes are included. With only `app` given, the settings are left as they are. `check_order=False` turns the check off, for an app that routes an undecorated function on purpose while its `@template` wrapper is used elsewhere (call `check_views(app, ignore=[...])` in a test instead).

[builtins](../reference/chameleon_rs.PageTemplate.builtins.md): names every template can use without the view passing them (pages and partials), such as `{'cache_id': build_cache_id}`; see [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure).

Raises [chameleon_rs.web.TemplateError](../reference/web.TemplateError.md#chameleon_rs.web.TemplateError) if the folder is missing or not a directory, and `TypeError` if `app` is not a Starlette application.
