# compat.install()

Makes `import chameleon` (and its submodules) resolve to chameleon-rs and, with `integrations` (the default), `import chameleon_partials` / `import chameleon_flask` / `import fastapi_chameleon` / `import chameleon_robyn` to the built-ins (see the module docs). Without it, those names import the original packages, even if an earlier call mapped them. Modules already imported under these names are replaced, with a `RuntimeWarning` naming them (code that imported them keeps its references). Idempotent; returns the module that `import chameleon` now gives.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/__init__.py#L134-L176)

``` python
compat.install(
    *,
    integrations=True,
)
```
