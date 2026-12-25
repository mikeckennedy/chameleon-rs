# litestar.clear()

Forgets the handlers' process-wide folder and settings, so a later `global_init()` takes effect. The partials' folder and the settings [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure) makes for every template stay: [chameleon_rs.clear()](../reference/clear.md#chameleon_rs.clear) resets everything, between tests for example.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L622-L626)

``` python
litestar.clear()
```
