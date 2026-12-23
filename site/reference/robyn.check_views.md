# robyn.check_views()

Raises [chameleon_rs.web.DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError) if a route of `app` (a Robyn app, with the routes of the SubRouters it includes, or a SubRouter) calls a handler that `@template` wrapped after the route registered it. Runs by itself when the app starts, for an app given to `configure(app=...)`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/robyn.py#L437-L449)

``` python
robyn.check_views(
    app,
    ignore=(),
)
```

It cannot tell the mistake from a function routed raw on purpose whose `@template` wrapper is used elsewhere (called from another handler, or routed on another app): list such functions in `ignore`.
