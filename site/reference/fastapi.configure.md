# fastapi.configure()

Configures where templates live and how they load, for the whole process (the same as [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure): for views and for [render_partial](../reference/render_partial.md#chameleon_rs.render_partial)). Settings left out keep their current values.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/fastapi.py#L135-L170)

``` python
fastapi.configure(
    template_folder=None,
    *,
    auto_reload=None,
    restricted_namespace=None,
    builtins=None,
    app=None,
    check_order=True,
)
```

`app`: the FastAPI (or Starlette) app checks its views when it starts (in its lifespan, or before its first request when no lifespan runs): a view its routes registered before `@template` wrapped it (`@template` written above `@app.get`) raises [chameleon_rs.web.DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError). Sub-routers and mounted apps are included. With only `app` given, the settings are left as they are. `check_order=False` turns the check off, for an app that routes an undecorated function on purpose while its `@template` wrapper is used elsewhere (call `check_views(app, ignore=[...])` in a test instead).

[builtins](../reference/chameleon_rs.PageTemplate.builtins.md): names every template can use without the view passing them (pages and partials), such as `{'cache_id': build_cache_id}`; see [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure).

Raises [FastAPIChameleonException](../reference/fastapi.FastAPIChameleonException.md#chameleon_rs.fastapi.FastAPIChameleonException) if the folder is missing or not a directory, and `TypeError` if `app` is not a FastAPI or Starlette application (an `APIRouter` is checked through the app that includes it).
