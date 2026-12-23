# fastapi.check_views()

Raises [chameleon_rs.web.DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError) if a route of `app` (sub-routers and mounted apps included) calls a view that `@template` wrapped after the route registered it. Runs by itself when the app starts, for an app given to `configure(app=...)`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/fastapi.py#L212-L221)

``` python
fastapi.check_views(
    app,
    ignore=(),
)
```

It cannot tell the mistake from a function routed raw on purpose whose `@template` wrapper is used elsewhere (called from another view, or routed on another app): list such functions in `ignore`.
