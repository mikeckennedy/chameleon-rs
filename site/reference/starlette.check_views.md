# starlette.check_views()

Raises [chameleon_rs.web.DecoratorOrderError](../reference/web.DecoratorOrderError.md#chameleon_rs.web.DecoratorOrderError) if a route of `app` (a Starlette app or a `Router`; mounted apps, `Host` and `HTTPEndpoint` classes included) calls a view that `@template` wrapped after the route registered it. Runs by itself when the app starts, for an app given to `configure(app=...)`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L527-L539)

``` python
starlette.check_views(
    app,
    ignore=(),
)
```

It cannot tell the mistake from a function routed raw on purpose whose `@template` wrapper is used elsewhere (called from another view, or routed on another app): list such functions in `ignore`.
